#!/usr/bin/env python3
"""Validate contract: docprims-extraction/v0 schemas, inventory, cross-artifact tie-outs, fixed-point geometry & rotation vectors, and negative controls."""

from __future__ import annotations

import copy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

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
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=True) as tmp:
        json.dump(obj, tmp, ensure_ascii=False)
        tmp.flush()
        res = goneat_validate_data(schema_path, Path(tmp.name))
        if res.returncode == 0:
            raise ControlFailure(f"schema negative control unexpectedly passed ({label})")


def assert_semantic_failure(fn, label: str) -> None:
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

    # 4. Fractional font metric & Type3 FontMatrix advance vector
    w_scaled = 500_250_000  # 500.25 in 1/1000 glyph units
    w_em = round_div(w_scaled, 1000)
    require(w_em == 500_250, "fractional metric w_em mismatch")
    fn_a_type3 = 2_000_000  # FontMatrix a = 0.002 -> normalized * 1000 = 2.0 (2_000_000)
    w_font_x = round_div(w_em * fn_a_type3, SCALE)
    tx_upt = round_div(round_div(w_font_x * 12_000_000, SCALE) * 100_000_000, 100 * SCALE)
    require(tx_upt == 12_006_000, f"Type3 fractional advance mismatch: {tx_upt}")

    # 5. Clockwise /Rotate 0/90/180/270 handedness & non-zero CropBox origin vectors
    # Letter box [0, 0, 612pt, 792pt], user box x=72..96, y=718..728 -> R90 bbox [718, 72, 728, 96], R270 bbox [64, 516, 74, 540]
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

    # Non-zero CropBox origin [10pt, 20pt, 210pt, 320pt]: all 4 corners map onto [0..width, 0..height]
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

    # Sub-millipoint page box (< 0.5 mpt = 499 upt) must fail closed
    assert_semantic_failure(
        lambda: map_user_to_page_upt(0, 0, (0, 0, 499, 10_000_000), 0),
        "sub-millipoint page width",
    )


def check_bbox(bbox: list[int], label: str) -> None:
    require(len(bbox) == 4, f"{label}: bbox length != 4")
    require(all(is_exact_int(v) for v in bbox), f"{label}: non-integer bbox {bbox}")
    require(bbox[0] <= bbox[2] and bbox[1] <= bbox[3], f"{label}: inverted bbox {bbox}")


def check_document_invariants(doc: dict[str, object], expected_format_kind: str, label: str) -> None:
    require(expected_format_kind in FORMAT_ALLOWED_KINDS, f"{label}: unsupported format kind {expected_format_kind}")
    allowed_containers, allowed_leaves = FORMAT_ALLOWED_KINDS[expected_format_kind]

    quality: dict[str, object] = doc["quality"]  # type: ignore[assignment]
    reasons: list[str] = quality["reasons"]  # type: ignore[assignment]
    require(reasons == sorted(reasons), f"{label}: quality.reasons not in ascending ASCII order: {reasons}")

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
                # Strict contiguous pre-order check: leaf MUST belong to the immediately preceding open container!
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

    # Cumulative byte-offset rule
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
        truncated_doc = "limit_truncated" in reasons
        completed_image_only = False
        has_unmapped = False
        for idx, p in enumerate(pages_list, start=1):
            if p["unmapped_glyph_count"] > 0:
                has_unmapped = True
            cid = f"p{idx}"
            is_final_walked_page = idx == total_pages
            if p["line_count"] == 0:
                require(cid not in containers, f"{label}: empty container {cid} present")
                require(p["utf8_bytes"] == 0 and p["scalar_count"] == 0, f"{label}: non-zero counts on empty page")
                # Only the final walked page could have been cut off mid-page before emitting lines!
                # Any earlier completed page (idx < total_pages) or non-truncated final page with 0 lines & images > 0 MUST trigger image_only_pages.
                if p["image_count"] > 0 and (not truncated_doc or not is_final_walked_page):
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
        if not any(p["line_count"] == 0 and p["image_count"] > 0 for p in pages_list):
            require("image_only_pages" not in reasons, f"{label}: spurious image_only_pages reason")
        if has_unmapped:
            require("undecodable_glyphs" in reasons, f"{label}: unmapped glyphs missing undecodable_glyphs reason")
        else:
            require("undecodable_glyphs" not in reasons, f"{label}: spurious undecodable_glyphs reason")


def check_coverage_profile(
    stem: str,
    cov: dict[str, object],
    doc: dict[str, object],
    expected_subject_uri: str,
) -> None:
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

    # Claim 0 MUST be the pages_enumerated prefix claim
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
    if "limit_truncated" not in reasons:
        require(expected_total == walked_count, f"{stem}: non-truncated run expected {expected_total} != {walked_count}")

    # Claims 1..M MUST be strictly ascending per-page utf8_bytes claims for line_count > 0 pages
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

    # Gaps tie-out: exact required gaps, sorted by (page, code), omitted when empty
    truncated = "limit_truncated" in reasons
    expected_gaps: list[dict[str, object]] = []
    for idx, p in enumerate(pages, start=1):
        p_str = str(idx)
        page_codes: list[str] = []
        is_last = idx == walked_count
        # If truncated mid-page on the last walked page before any lines fit, limit_truncated replaces image_only on that page
        if p["line_count"] == 0 and p["image_count"] > 0 and not (truncated and is_last):
            page_codes.append("image_only")
        if p["unmapped_glyph_count"] > 0:
            page_codes.append("undecodable_font")
        if truncated and is_last:
            page_codes.append("limit_truncated")
        for code in sorted(page_codes):
            expected_gaps.append({"code": code, "scope": {"partition": {"page": p_str}}})

    if not expected_gaps:
        require("gaps" not in cov, f"{stem}: empty gaps must be omitted when complete")
    else:
        require("gaps" in cov, f"{stem}: missing required gaps {expected_gaps}")
        require(cov["gaps"] == expected_gaps, f"{stem}: gaps {cov['gaps']} != expected {expected_gaps}")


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
        rec_q: dict[str, object] = rec["quality"]  # type: ignore[assignment]
        require(rec_q["reasons"] == sorted(rec_q["reasons"]), f"{stem}: receipt quality.reasons unsorted")  # type: ignore[arg-type]
        doc_path = EXAMPLES / f"{stem}.document.json"
        require(doc_path.exists(), f"{stem}: missing paired document {doc_path.name}")
        doc = read_json(doc_path)
        check_document_invariants(doc, fmt_kind, doc_path.name)
        require(
            rec["document_jcs_sha256"] == jcs_digest_via_goneat(doc_path),
            f"{stem}: document_jcs_sha256 mismatch",
        )
        require(rec["quality"] == doc["quality"], f"{stem}: receipt.quality != document.quality")

        cov_path = EXAMPLES / f"{stem}.coverage.json"
        if fmt_kind in ("pdf", "pptx"):
            require(cov_path.exists(), f"{stem}: paginated ok bundle missing {cov_path.name}")
            cov = read_json(cov_path)
            expected_subject_uri = f"urn:docprims:receipt:{jcs_hex_via_goneat(rec_path)}"
            check_coverage_profile(stem, cov, doc, expected_subject_uri)
        else:
            require(not cov_path.exists(), f"{stem}: non-paginated bundle unexpected coverage file")
    else:
        refusal: dict[str, object] = rec["refusal"]  # type: ignore[assignment]
        if refusal["kind"] == "limit_exceeded":
            code = str(refusal["code"])
            expected_budget = lim_obj["budgets"][code]  # type: ignore[index]
            require(
                refusal["budget"] == expected_budget,
                f"{stem}: refusal.budget {refusal['budget']} != limits.budgets[{code}] ({expected_budget})",
            )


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
    ex5_doc = read_json(EXAMPLES / "ex5-cap0-combined-reasons.document.json")
    ex6_doc = read_json(EXAMPLES / "ex6-xlsx-sparse-rows.document.json")
    def_lim = read_json(EXAMPLES / "default-limits.json")

    # N1: Wrong capability token or extra capability element
    bad = copy.deepcopy(ex1_doc)
    bad["capabilities"] = ["contract: wrong/v0"]
    assert_invalid_schema_obj(doc_schema, bad, "wrong capability token")
    bad2 = copy.deepcopy(ex1_doc)
    bad2["capabilities"] = ["contract: docprims-extraction/v0", "contract: extra/v0"]
    assert_invalid_schema_obj(doc_schema, bad2, "extra capability element in v0")

    # N2: Optional spelling violation (partial with empty reasons; complete with non-empty reasons)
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
        lambda: check_document_invariants(bad, "pdf", "unsorted-reasons"),
        "unsorted quality.reasons",
    )
    bad_missing_img = copy.deepcopy(ex5_doc)
    bad_missing_img["quality"] = {"status": "partial", "reasons": ["limit_truncated", "undecodable_glyphs"]}
    assert_semantic_failure(
        lambda: check_document_invariants(bad_missing_img, "pdf", "dropped-completed-page-image-only"),
        "dropped image_only_pages from completed page 1 under truncation",
    )

    # N4: Safe integer overflow > 2^53 - 1 in bbox_mpt
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][1]["loc"]["bbox_mpt"] = [0, 0, 9007199254740992, 1000]  # type: ignore[index]
    assert_invalid_schema_obj(doc_schema, bad, "integer > 2^53 - 1 in bbox_mpt")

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
    # Move b1 (index 2) after p2 (index 3)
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
    # 200 'é' characters = 200 scalars (passes JSON Schema maxLength=256) but 400 UTF-8 bytes (> 256)!
    bad_xlsx_utf8["blocks"][0]["loc"]["sheet_name"] = "é" * 200  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_xlsx_utf8, "xlsx", "xlsx-sheet-name-utf8-overflow"),
        "sheet_name exceeding 256 UTF-8 bytes",
    )

    # N11: Coverage profile mutations (dropped image_only gap, float volume, expected < observed, extra page claim)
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

    # N12: Encrypted success receipt restricted to PDF Standard R2-R6
    bad = copy.deepcopy(ex1_rec)
    bad["security_posture"]["handler"] = "Adobe.PubSec"  # type: ignore[index]
    assert_invalid_schema_obj(receipt_schema, bad, "encrypted outcome=ok with non-standard handler")
    bad = copy.deepcopy(ex1_rec)
    bad["security_posture"]["revision"] = 1  # type: ignore[index]
    assert_invalid_schema_obj(receipt_schema, bad, "encrypted outcome=ok with revision 1")
    bad = copy.deepcopy(ex1_rec)
    bad["format"] = {"family": "ooxml", "kind": "docx"}
    assert_invalid_schema_obj(receipt_schema, bad, "encrypted outcome=ok on non-pdf format")

    # N13: Refusal carrying forbidden observed field or mismatched kind/code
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

    # N14: Cross-artifact tie-out mutation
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

    print(
        "docprims-extraction/v0: all schemas, 21 inventoried examples, geometry/rotation vectors, cross-artifact JCS tie-outs, and 29 negative controls PASSED."
    )


if __name__ == "__main__":
    main()
