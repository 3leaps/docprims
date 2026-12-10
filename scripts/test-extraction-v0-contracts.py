#!/usr/bin/env python3
"""Validate contract: docprims-extraction/v0 schemas, inventory, cross-artifact tie-outs, fixed-point geometry vectors, and negative controls."""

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
)


class ControlFailure(AssertionError):
    pass


def require(cond: bool, msg: str) -> None:
    if not cond:
        raise ControlFailure(msg)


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


def mat_mul(m1: tuple[int, int, int, int, int, int], m2: tuple[int, int, int, int, int, int]) -> tuple[int, int, int, int, int, int]:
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


def verify_fixed_point_geometry_vectors() -> None:
    # Signed half-away-from-zero boundary checks
    require(round_div(500, 1000) == 1, "round_div +0.5 must round to +1")
    require(round_div(-500, 1000) == -1, "round_div -0.5 must round to -1")
    require(round_div(499, 1000) == 0, "round_div +0.499 must round to 0")
    require(round_div(-499, 1000) == 0, "round_div -0.499 must round to 0")

    # Discriminating vector: sum-before-round vs per-product-round
    # a = c = 500_000 (0.5), x_upt = y_upt = 1, e = 499 -> exact x*a + y*c = 1_000_000 -> round_div = 1 + 499 = 500 upt -> 1 mpt!
    # (Whereas rounding x*a and y*c separately would give 1 + 1 + 499 = 501 upt; or with x=y=1, a=c=400_000, e=499:
    # sum-before-round: round_div(800_000, 1_000_000) + 499 = 1 + 499 = 500 upt -> 1 mpt,
    # whereas separate product round: 0 + 0 + 499 = 499 upt -> 0 mpt!)
    m_disc = (400_000, 0, 400_000, 0, 499, 0)
    x_upt, _ = transform_pt(1, 1, m_disc)
    require(x_upt == 500 and round_div(x_upt, 1000) == 1, "sum-before-round discriminating vector failed")

    # Association check: Trm = (M_text_param x Tm) x CTM
    m_text = (12_000_000, 0, 0, 12_000_000, 0, 0)
    tm = (707_107, 707_107, -707_107, 707_107, 72_000_000, 720_000_000)
    ctm = (1_000_000, 0, 0, 1_000_000, 0, 0)
    trm = mat_mul(mat_mul(m_text, tm), ctm)
    require(trm == (8_485_284, 8_485_284, -8_485_284, 8_485_284, 72_000_000, 720_000_000), "rotated Trm vector mismatch")


def check_bbox(bbox: list[int], label: str) -> None:
    require(len(bbox) == 4, f"{label}: bbox length != 4")
    require(bbox[0] <= bbox[2] and bbox[1] <= bbox[3], f"{label}: inverted bbox {bbox}")


def check_document_invariants(doc: dict[str, object], expected_format_kind: str | None, label: str) -> None:
    quality: dict[str, object] = doc["quality"]  # type: ignore[assignment]
    reasons: list[str] = quality["reasons"]  # type: ignore[assignment]
    require(reasons == sorted(reasons), f"{label}: quality.reasons not in ascending ASCII order: {reasons}")

    paginated = expected_format_kind in ("pdf", "pptx") if expected_format_kind is not None else ("pages" in doc)
    if paginated:
        require("pages" in doc, f"{label}: paginated format requires pages[]")
    else:
        require("pages" not in doc, f"{label}: non-paginated format must omit pages[]")

    text_str: str = doc["text"]  # type: ignore[assignment]
    text_bytes = text_str.encode("utf-8")

    for ch in text_str:
        cp = ord(ch)
        ok = (
            cp in (0x09, 0x0A)
            or (0x20 <= cp <= 0xD7FF)
            or (0xE000 <= cp <= 0xFFFD)
            or (0x10000 <= cp <= 0x10FFFF)
        ) and not (0x7F <= cp <= 0x9F)
        require(ok, f"{label}: forbidden scalar U+{cp:04X}")

    blocks: list[dict[str, object]] = doc["blocks"]  # type: ignore[assignment]
    seen_ids: set[str] = set()
    containers: dict[str, dict[str, object]] = {}
    leaves: list[dict[str, object]] = []
    parent_to_children: dict[str, list[str]] = {}

    for blk in blocks:
        bid = str(blk["id"])
        require(bid not in seen_ids, f"{label}: duplicate block id {bid}")
        seen_ids.add(bid)
        loc: dict[str, object] = blk["loc"]  # type: ignore[assignment]
        if loc["kind"] == "pdf:locator":
            check_bbox(loc["bbox_mpt"], f"{label}:{bid}")  # type: ignore[arg-type]

        if "children" in blk:
            containers[bid] = blk
            parent_to_children[bid] = []
            pnum = int(bid[1:])
            if blk["kind"] == "pdf:page":
                require(loc["page"] == pnum, f"{label}: {bid} loc.page {loc['page']} != {pnum}")
            elif blk["kind"] == "pptx:slide":
                require(loc["slide"] == pnum, f"{label}: {bid} loc.slide {loc['slide']} != {pnum}")
        else:
            leaves.append(blk)
            if "parent" in blk:
                pid = str(blk["parent"])
                require(pid in containers, f"{label}: leaf {bid} precedes or misses parent {pid}")
                parent_to_children[pid].append(bid)
                pnum = int(pid[1:])
                if blk["kind"] == "pdf:line":
                    require(loc["page"] == pnum, f"{label}: {bid} loc.page {loc['page']} != parent {pid}")
                elif blk["kind"] == "pptx:paragraph":
                    require(loc["slide"] == pnum, f"{label}: {bid} loc.slide {loc['slide']} != parent {pid}")

    # Cumulative byte-offset rule (catches repeated identical lines pointing to wrong slice)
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

    if "pages" in doc:
        pages: list[dict[str, int]] = doc["pages"]  # type: ignore[assignment]
        has_image_only_page = False
        has_unmapped = False
        for idx, p in enumerate(pages, start=1):
            require(p["page"] == idx, f"{label}: non-sequential page {p['page']}")
            if p["unmapped_glyph_count"] > 0:
                has_unmapped = True
            cid = f"p{idx}"
            if p["line_count"] == 0:
                require(cid not in containers, f"{label}: empty container {cid} present")
                require(p["utf8_bytes"] == 0 and p["scalar_count"] == 0, f"{label}: non-zero counts on empty page")
                if p["image_count"] > 0:
                    has_image_only_page = True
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
        if has_image_only_page and "limit_truncated" not in reasons:
            require("image_only_pages" in reasons, f"{label}: image-only page missing image_only_pages reason")
        if has_unmapped:
            require("undecodable_glyphs" in reasons, f"{label}: unmapped glyphs missing undecodable_glyphs reason")


def check_bundle_tie_out(
    stem: str,
    rec_path: Path,
    rec: dict[str, object],
    limits_by_id: dict[tuple[str, int], tuple[Path, dict[str, object], str]],
) -> None:
    # 1. Verify limits_profile tie-out & full LimitsProfile JCS digest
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

        # Coverage sidecar tie-out
        cov_path = EXAMPLES / f"{stem}.coverage.json"
        if fmt_kind in ("pdf", "pptx"):
            require(cov_path.exists(), f"{stem}: paginated ok bundle missing {cov_path.name}")
        if cov_path.exists():
            cov = read_json(cov_path)
            expected_subject_uri = f"urn:docprims:receipt:{jcs_hex_via_goneat(rec_path)}"
            require(
                cov["subject"] == {"subject_uri": expected_subject_uri},
                f"{stem}: coverage subject {cov['subject']} != {expected_subject_uri}",
            )
            require(
                cov["coverage_state"] == doc["quality"]["status"],  # type: ignore[index]
                f"{stem}: coverage_state != document.quality.status",
            )
            pages: list[dict[str, int]] = doc["pages"]  # type: ignore[assignment]
            claims: list[dict[str, object]] = cov["claims"]  # type: ignore[assignment]
            enum_claims = [c for c in claims if c["scope"] == {"prefix": "pages"}]
            require(len(enum_claims) == 1, f"{stem}: expected 1 pages_enumerated claim")
            require(
                enum_claims[0]["volume"]["observed"] == len(pages),  # type: ignore[index]
                f"{stem}: pages_enumerated observed != len(document.pages)",
            )
            page_claims = {
                int(c["scope"]["partition"]["page"]): int(c["volume"]["observed"])  # type: ignore[index]
                for c in claims
                if "partition" in c["scope"]  # type: ignore[operator]
            }
            for p in pages:
                if p["line_count"] > 0:
                    require(
                        page_claims.get(p["page"]) == p["utf8_bytes"],
                        f"{stem}: page {p['page']} coverage utf8_bytes mismatch",
                    )
                else:
                    require(p["page"] not in page_claims, f"{stem}: 0-line page {p['page']} must not claim utf8_bytes")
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
    # Fail closed if Crucible coverage-attestation schema or expected fixture inventory is missing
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
    ex5_doc = read_json(EXAMPLES / "ex5-cap0-combined-reasons.document.json")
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

    # N3: Unsorted quality.reasons rejected semantically
    bad = copy.deepcopy(ex5_doc)
    bad["quality"] = {"status": "partial", "reasons": ["undecodable_glyphs", "limit_truncated"]}
    assert_semantic_failure(
        lambda: check_document_invariants(bad, "pdf", "unsorted-reasons"),
        "unsorted quality.reasons",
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

    # N6: Block kind coupled to wrong locator kind (pdf:line with xml:locator)
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][1]["loc"] = {"kind": "xml:locator", "index": 0}  # type: ignore[index]
    assert_invalid_schema_obj(doc_schema, bad, "pdf:line with xml:locator")

    # N7: PPTX slide container with paragraph_index or PPTX paragraph leaf missing paragraph_index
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

    # N8: Repeated identical text leaves pointing at the same [2, 3) slice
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

    # N9: Inverted bbox or container bbox not equal to child union
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][0]["loc"]["bbox_mpt"] = [0, 0, 999999, 999999]  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad, "pdf", "bad-container-union"),
        "container bbox != child union",
    )

    # N10: Receipt format family/kind mismatch & security_posture contradictions
    bad = copy.deepcopy(ex1_rec)
    bad["format"] = {"family": "text", "kind": "pdf"}
    assert_invalid_schema_obj(receipt_schema, bad, "format family=text with kind=pdf")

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

    # N11: Refusal carrying forbidden observed field or mismatched kind/code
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

    # N12: Cross-artifact tie-out mutation (wrong effective_limits_jcs_sha256 or mismatched refusal budget)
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

    bad_lim = copy.deepcopy(def_lim)
    bad_lim["budgets"]["unknown_budget"] = 10  # type: ignore[index]
    assert_invalid_schema_obj(limits_schema, bad_lim, "unknown budget field")

    print(
        "docprims-extraction/v0: all schemas, 19 inventoried examples, geometry vectors, cross-artifact JCS tie-outs, and 18 negative controls PASSED."
    )


if __name__ == "__main__":
    main()
