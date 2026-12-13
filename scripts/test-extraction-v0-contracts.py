#!/usr/bin/env python3
"""Validate contract: docprims-extraction/v0 schemas, inventory, cross-artifact tie-outs, fixed-point geometry/rotation/admission vectors, and negative controls."""

from __future__ import annotations

import bisect
import copy
import hashlib
import heapq
import json
from dataclasses import dataclass, field
import html.entities
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
import xml.parsers.expat as expat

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


def assert_semantic_failure(fn, label: str, *, expected_substr: str | None = None) -> None:
    global SEMANTIC_NEG_CONTROLS
    SEMANTIC_NEG_CONTROLS += 1
    try:
        fn()
    except ControlFailure as exc:
        if expected_substr is not None and expected_substr not in str(exc):
            raise ControlFailure(
                f"semantic negative control failed for unexpected reason ({label}): expected {expected_substr!r}, got {str(exc)!r}"
            ) from exc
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
    require(0 < user_unit_scaled <= 75_000_000_000, f"invalid /UserUnit scaled={user_unit_scaled}")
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


class CompactCMapTable:
    """Compact O(R log R) sweep-line compiled interval CMap table with O(log R) binary-search lookup (<= 65536 records)."""

    def __init__(self) -> None:
        self.record_count = 0
        self.build_steps = 0
        self.last_lookup_steps = 0
        self._raw_by_len: dict[int, list[tuple[int, int, str, int | None]]] = {1: [], 2: [], 3: [], 4: []}
        self._compiled_by_len: dict[int, tuple[list[int], list[tuple[int, int, str, int | None]]]] = {}
        self._dirty_lens: set[int] = set()

    def add_bfrange_string(self, src_lo_hex: str, src_hi_hex: str, dst_scalars: str) -> None:
        require(len(src_lo_hex) == len(src_hi_hex) and len(src_lo_hex) % 2 == 0, "malformed: invalid_cmap hex len")
        byte_len = len(src_lo_hex) // 2
        require(1 <= byte_len <= 4, f"malformed: invalid_cmap byte_len={byte_len}")
        lo = int(src_lo_hex, 16)
        hi = int(src_hi_hex, 16)
        require(lo <= hi, "malformed: invalid_cmap inverted bfrange")
        check_glyph_expansion_bound(dst_scalars, component_count=1, is_cmap=True)
        self.record_count += 1
        require(self.record_count <= 65_536, "malformed: invalid_cmap > 65536 mapping records")
        if dst_scalars == "":
            entry = (lo, hi, "", None)
        else:
            entry = (lo, hi, dst_scalars[:-1], ord(dst_scalars[-1]))
        self._raw_by_len[byte_len].append(entry)
        self._dirty_lens.add(byte_len)

    def compile(self) -> None:
        for byte_len in list(self._dirty_lens):
            defs = self._raw_by_len[byte_len]
            if not defs:
                self._compiled_by_len[byte_len] = ([], [])
                continue
            events: list[tuple[int, int, int]] = []
            for seq, (lo, hi, _, _) in enumerate(defs):
                events.append((lo, 0, seq))
                events.append((hi + 1, 1, seq))
                self.build_steps += 2
            events.sort(key=lambda e: e[0])
            heap: list[int] = []
            ended: set[int] = set()
            intervals: list[tuple[int, int, str, int | None]] = []
            i = 0
            n_ev = len(events)
            while i < n_ev:
                pos = events[i][0]
                while i < n_ev and events[i][0] == pos:
                    _, kind, seq = events[i]
                    if kind == 0:
                        heapq.heappush(heap, -seq)
                    else:
                        ended.add(seq)
                    self.build_steps += 1
                    i += 1
                while heap and (-heap[0]) in ended:
                    heapq.heappop(heap)
                    self.build_steps += 1
                if i < n_ev and heap:
                    next_pos = events[i][0]
                    win_seq = -heap[0]
                    d_lo, _, d_pre, d_last = defs[win_seq]
                    seg_lo = pos
                    seg_hi = next_pos - 1
                    shifted_last = None if d_last is None else d_last + (seg_lo - d_lo)
                    if (
                        intervals
                        and intervals[-1][1] + 1 == seg_lo
                        and intervals[-1][2] == d_pre
                        and (
                            (intervals[-1][3] is None and shifted_last is None)
                            or (
                                intervals[-1][3] is not None
                                and shifted_last is not None
                                and intervals[-1][3] + (seg_lo - intervals[-1][0]) == shifted_last
                            )
                        )
                    ):
                        p_lo, _, p_pre, p_last = intervals[-1]
                        intervals[-1] = (p_lo, seg_hi, p_pre, p_last)
                    else:
                        intervals.append((seg_lo, seg_hi, d_pre, shifted_last))
            starts = [iv[0] for iv in intervals]
            self._compiled_by_len[byte_len] = (starts, intervals)
        self._dirty_lens.clear()

    def interval_count(self, byte_len: int) -> int:
        if self._dirty_lens:
            self.compile()
        return len(self._compiled_by_len.get(byte_len, ([], []))[1])

    def lookup(self, byte_len: int, code: int) -> str | None:
        if self._dirty_lens:
            self.compile()
        starts, intervals = self._compiled_by_len.get(byte_len, ([], []))
        if not intervals:
            self.last_lookup_steps = 0
            return None
        lo_i, hi_i = 0, len(starts)
        steps = 0
        while lo_i < hi_i:
            steps += 1
            mid = (lo_i + hi_i) // 2
            if code < starts[mid]:
                hi_i = mid
            else:
                lo_i = mid + 1
        self.last_lookup_steps = steps
        idx = lo_i - 1
        if idx < 0:
            return None
        lo, hi, pre, last_cp = intervals[idx]
        if code > hi:
            return None
        if last_cp is None:
            return ""
        mapped_cp = last_cp + (code - lo)
        require(
            0 <= mapped_cp <= 0x10FFFF and not (0xD800 <= mapped_cp <= 0xDFFF),
            f"malformed: invalid_cmap mapped scalar out of range U+{mapped_cp:04X}",
        )
        return pre + chr(mapped_cp)


class CompactCIDWidthTable:
    """Compact O(R log R) sweep-line compiled CID /W width table with O(log R) lookup (<= 65536 records)."""

    def __init__(self, default_w_scaled: int = 1000 * SCALE) -> None:
        self.default_w = default_w_scaled
        self.record_count = 0
        self.build_steps = 0
        self.last_lookup_steps = 0
        self._raw_defs: list[tuple[int, int, int]] = []
        self._starts: list[int] = []
        self._intervals: list[tuple[int, int, int]] = []
        self._dirty = False

    def add_range(self, c_first: int, c_last: int, w_scaled: int) -> None:
        require(0 <= c_first <= c_last <= 65_535, "malformed: invalid_pdf_object bad CID /W range")
        self.record_count += 1
        require(self.record_count <= 65_536, "malformed: invalid_pdf_object > 65536 CID /W records")
        self._raw_defs.append((c_first, c_last, w_scaled))
        self._dirty = True

    def compile(self) -> None:
        if not self._dirty:
            return
        events: list[tuple[int, int, int]] = []
        for seq, (lo, hi, _) in enumerate(self._raw_defs):
            events.append((lo, 0, seq))
            events.append((hi + 1, 1, seq))
            self.build_steps += 2
        events.sort(key=lambda e: e[0])
        heap: list[int] = []
        ended: set[int] = set()
        intervals: list[tuple[int, int, int]] = []
        i = 0
        n_ev = len(events)
        while i < n_ev:
            pos = events[i][0]
            while i < n_ev and events[i][0] == pos:
                _, kind, seq = events[i]
                if kind == 0:
                    heapq.heappush(heap, -seq)
                else:
                    ended.add(seq)
                self.build_steps += 1
                i += 1
            while heap and (-heap[0]) in ended:
                heapq.heappop(heap)
                self.build_steps += 1
            if i < n_ev and heap:
                next_pos = events[i][0]
                win_w = self._raw_defs[-heap[0]][2]
                seg_lo = pos
                seg_hi = next_pos - 1
                if intervals and intervals[-1][1] + 1 == seg_lo and intervals[-1][2] == win_w:
                    intervals[-1] = (intervals[-1][0], seg_hi, win_w)
                else:
                    intervals.append((seg_lo, seg_hi, win_w))
        self._intervals = intervals
        self._starts = [iv[0] for iv in intervals]
        self._dirty = False

    @property
    def intervals(self) -> list[tuple[int, int, int]]:
        if self._dirty:
            self.compile()
        return self._intervals

    def lookup(self, cid: int) -> int:
        if self._dirty:
            self.compile()
        if not self._intervals:
            self.last_lookup_steps = 0
            return self.default_w
        lo_i, hi_i = 0, len(self._starts)
        steps = 0
        while lo_i < hi_i:
            steps += 1
            mid = (lo_i + hi_i) // 2
            if cid < self._starts[mid]:
                hi_i = mid
            else:
                lo_i = mid + 1
        self.last_lookup_steps = steps
        idx = lo_i - 1
        if idx >= 0 and self._intervals[idx][0] <= cid <= self._intervals[idx][1]:
            return self._intervals[idx][2]
        return self.default_w


def assemble_line_with_space_midpoints(
    items: list[tuple[int, int, int, int, str]],
    space_boxes: list[tuple[int, int]],
) -> str:
    """Items: (x0_mpt, x1_mpt, font_size_mpt, seq, scalars); space_boxes: (x0_mpt, x1_mpt)."""
    ordered = sorted(items, key=lambda it: (it[0], it[3]))
    mids_2x = sorted(w0 + w1 for w0, w1 in space_boxes)
    out: list[str] = []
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
                    if lo <= hi:
                        sp_idx = bisect.bisect_left(mids_2x, lo)
                        if sp_idx < len(mids_2x) and mids_2x[sp_idx] <= hi:
                            need_space = True
                if need_space:
                    out.append(" ")
        out.append(item[4])
    return "".join(out).strip(" \t")


def parse_col_1based(cell_ref: str) -> int:
    m = re.match(r"\A([A-Z]+)[1-9][0-9]*\Z", cell_ref)
    require(m is not None, "malformed: invalid_xml bad cell ref")
    col = 0
    for ch in m.group(1):  # type: ignore[union-attr]
        col = col * 26 + (ord(ch) - 64)
        require(col <= 16384, "malformed: invalid_xml column out of range (> 16384)")
    return col


def parse_ascii_nonneg_xml_int(raw: str, upper_exclusive: int) -> int:
    s = raw.strip(" \t\r\n")
    require(len(s) >= 1, "malformed: invalid_xml empty shared-string index")
    acc = 0
    for ch in s:
        require("0" <= ch <= "9", "malformed: invalid_xml non-ASCII shared-string index")
        acc = acc * 10 + (ord(ch) - 48)
        require(acc < upper_exclusive, "malformed: invalid_xml out-of-range shared-string index")
    return acc


def verify_strict_xml_and_depth(xml_text: str, max_object_depth: int | None = None) -> int:
    """Validate XML 1.0 text in a single streaming Expat pass: reject any <!DOCTYPE or <!ENTITY
    declaration (bare, internal subset, unused, or external SYSTEM/PUBLIC) with `malformed: invalid_xml`
    before entity registration/expansion while allowing declaration-like strings inside comments/CDATA,
    and enforce 1-based element nesting depth (`root == depth 1`) when `max_object_depth` is given."""
    depth = 0
    max_seen = 0
    parser = expat.ParserCreate("UTF-8")

    def forbid_decl(*_args: object) -> None:
        raise ControlFailure("malformed: invalid_xml (DOCTYPE/ENTITY declaration prohibited)")

    def on_start(_name: str, _attrs: dict[str, str]) -> None:
        nonlocal depth, max_seen
        depth += 1
        if max_object_depth is not None and depth > max_object_depth:
            raise ControlFailure(f"limit_exceeded: max_object_depth ({depth} > {max_object_depth})")
        if depth > max_seen:
            max_seen = depth

    def on_end(_name: str) -> None:
        nonlocal depth
        depth -= 1

    parser.StartDoctypeDeclHandler = forbid_decl
    parser.EntityDeclHandler = forbid_decl
    parser.UnparsedEntityDeclHandler = forbid_decl
    parser.NotationDeclHandler = forbid_decl
    parser.ExternalEntityRefHandler = lambda *_a: 0
    parser.StartElementHandler = on_start
    parser.EndElementHandler = on_end
    try:
        parser.Parse(xml_text, True)
    except expat.ExpatError as exc:
        raise ControlFailure(f"malformed: invalid_xml ({exc})") from exc
    return max_seen


def strict_xml_fromstring(xml_text: str, max_object_depth: int | None = None) -> ET.Element:
    verify_strict_xml_and_depth(xml_text, max_object_depth=max_object_depth)
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ControlFailure(f"malformed: invalid_xml ({exc})") from exc


def prepare_shared_strings(raw_entries: list[str]) -> list[tuple[str, int, bool]]:
    """Pre-normalize sharedStrings once: returns (normalized_str, utf8_byte_len, has_non_ws)."""
    out: list[tuple[str, int, bool]] = []
    for raw in raw_entries:
        norm = filter_hygiene(raw).replace("\t", " ").replace("\n", " ")
        out.append((norm, len(norm.encode("utf-8")), norm.strip(TRIM_WS) != ""))
    return out


SPREADSHEETML_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _xml_local_and_ns(tag: str) -> tuple[str, str]:
    if tag.startswith("{"):
        ns, loc = tag[1:].split("}", 1)
        return loc, ns
    return tag, ""


def _find_xlsx_child(parent: ET.Element, local_name: str, expected_ns: str) -> ET.Element | None:
    for ch in parent:
        loc, ns = _xml_local_and_ns(ch.tag)
        if loc == local_name and ns == expected_ns:
            return ch
    return None


def decode_and_admit_xlsx_row_xml(
    row_xml: str,
    *,
    shared_table: list[tuple[str, int, bool]] | None = None,
    emitted_blocks: int = 0,
    emitted_bytes: int = 0,
    max_blocks: int = 50_000,
    max_output_bytes: int = 52_428_800,
    overflow_policy: str = "refuse",
) -> tuple[list[str] | None, bool, int]:
    """Decode <row> (unqualified, default SpreadsheetML xmlns, or prefixed SpreadsheetML xmlns)
    with pre-materialization shared-string byte accounting.
    Returns (cells_or_None, truncated_stop, copied_shared_bytes)."""
    root = strict_xml_fromstring(row_xml)
    root_loc, row_ns = _xml_local_and_ns(root.tag)
    require(
        root_loc == "row" and row_ns in ("", SPREADSHEETML_NS),
        f"malformed: invalid_xml bad <row> root tag {root.tag!r}",
    )
    prev_col = 0
    # Store lightweight descriptors: col -> (is_shared, index_or_str, utf8_len, has_non_ws)
    descriptors: dict[int, tuple[bool, int | str, int, bool]] = {}
    for c_el in root:
        c_loc, c_ns = _xml_local_and_ns(c_el.tag)
        if c_loc != "c" or c_ns != row_ns:
            continue
        ref = c_el.get("r")
        col = parse_col_1based(ref) if ref is not None else prev_col + 1
        require(
            prev_col < col <= 16384,
            f"malformed: invalid_xml column out of range or non-increasing ({col} after {prev_col})",
        )
        prev_col = col
        ctype = c_el.get("t", "n")
        if ctype == "s":
            require(shared_table is not None, "malformed: invalid_xml missing sharedStrings table")
            v_el = _find_xlsx_child(c_el, "v", row_ns)
            require(v_el is not None and v_el.text is not None, "malformed: invalid_xml missing <v> on t='s' cell")
            idx = parse_ascii_nonneg_xml_int(v_el.text or "", len(shared_table))  # type: ignore[arg-type]
            _, s_len, s_non_ws = shared_table[idx]  # type: ignore[index]
            descriptors[col] = (True, idx, s_len, s_non_ws)
            continue

        raw_val = ""
        if ctype == "inlineStr":
            is_el = _find_xlsx_child(c_el, "is", row_ns)
            if is_el is not None:
                parts: list[str] = []
                is_stack: list[ET.Element] = [is_el]
                while is_stack:
                    cur_is = is_stack.pop()
                    local_nm, cur_ns = _xml_local_and_ns(cur_is.tag)
                    if cur_ns == row_ns and local_nm == "rPh":
                        continue
                    if cur_ns == row_ns and local_nm == "t":
                        parts.append(cur_is.text or "")
                        continue
                    for ch_is in reversed(list(cur_is)):
                        is_stack.append(ch_is)
                raw_val = "".join(parts)
        elif ctype == "b":
            v_el = _find_xlsx_child(c_el, "v", row_ns)
            v_txt = (v_el.text or "") if v_el is not None else ""
            low = ascii_lower(v_txt.strip(TRIM_WS))
            raw_val = "TRUE" if low in ("1", "true") else ("FALSE" if low in ("0", "false") else v_txt)
        else:
            v_el = _find_xlsx_child(c_el, "v", row_ns)
            raw_val = (v_el.text or "") if v_el is not None else ""
        cleaned = filter_hygiene(raw_val).replace("\t", " ").replace("\n", " ")
        descriptors[col] = (False, cleaned, len(cleaned.encode("utf-8")), cleaned.strip(TRIM_WS) != "")

    non_empty_cols = [col for col, desc in descriptors.items() if desc[3]]
    if not non_empty_cols:
        return None, False, 0
    c_last = max(non_empty_cols)

    # Pre-materialization UTF-8 byte & block budget check BEFORE copying shared strings!
    prospective_bytes = (c_last - 1) + sum(
        descriptors[col][2] for col in descriptors if col <= c_last
    )
    sep_bytes = 0 if emitted_blocks == 0 else 1
    if emitted_blocks + 1 > max_blocks:
        if overflow_policy == "refuse":
            raise ControlFailure("limit_exceeded: max_blocks")
        return None, True, 0
    if emitted_bytes + sep_bytes + prospective_bytes > max_output_bytes:
        if overflow_policy == "refuse":
            raise ControlFailure("limit_exceeded: max_output_bytes")
        return None, True, 0

    copied_shared_bytes = 0
    cells: list[str] = []
    for col in range(1, c_last + 1):
        desc = descriptors.get(col)
        if desc is None:
            cells.append("")
        elif desc[0]:
            s_val, s_len, _ = shared_table[int(desc[1])]  # type: ignore[index]
            copied_shared_bytes += s_len
            cells.append(s_val)
        else:
            cells.append(str(desc[1]))
    return cells, False, copied_shared_bytes


def decode_xlsx_row_xml(row_xml: str, shared_strings: list[str] | None = None) -> list[str] | None:
    tbl = prepare_shared_strings(shared_strings) if shared_strings is not None else None
    cells, _, _ = decode_and_admit_xlsx_row_xml(row_xml, shared_table=tbl)
    return cells


def normalize_ooxml_part_target(base_dir: str, target: str) -> str:
    require("\\" not in target and target != "", f"malformed: invalid_ooxml_part_name ({target!r})")
    # Remove at most ONE leading root-anchor slash so "//..." fails empty-segment validation
    joined = target[1:] if target.startswith("/") else f"{base_dir.rstrip('/')}/{target}"
    stack: list[str] = []
    for seg in joined.split("/"):
        require(seg != "", f"malformed: invalid_ooxml_part_name empty segment ({target!r})")
        if seg == ".":
            continue
        if seg == "..":
            require(len(stack) > 0, f"malformed: invalid_ooxml_part_name root escape ({target!r})")
            stack.pop()
        else:
            stack.append(seg)
    norm = "/".join(stack)
    base_prefix = base_dir.rstrip("/") + "/"
    require(norm.startswith(base_prefix), f"malformed: invalid_ooxml_part_name escaped {base_prefix!r} -> {norm!r}")
    require(1 <= len(norm.encode("utf-8")) <= 512, "malformed: invalid_ooxml_part_name > 512 UTF-8 bytes")
    return norm


def check_normalized_ooxml_part(part: str, required_prefix: str, label: str) -> None:
    part_bytes = len(part.encode("utf-8"))
    require(1 <= part_bytes <= 512, f"{label}: loc.part UTF-8 bytes {part_bytes} out of 1..512")
    require(
        "\\" not in part and not part.startswith("/") and not part.endswith("/"),
        f"{label}: unnormalized loc.part {part!r}",
    )
    segs = part.split("/")
    require(
        all(s not in ("", ".", "..") for s in segs),
        f"{label}: loc.part contains empty or dot/dotdot segment: {part!r}",
    )
    require(part.startswith(required_prefix), f"{label}: loc.part {part!r} outside {required_prefix!r}")


def decode_docx_paragraphs_xml(xml_fragment: str) -> list[str]:
    """Boundary-aware DOCX <w:p> extraction: rejects DOCTYPE/ENTITY declarations before parsing,
    flushes outer <w:p> buffer at nested <w:txbxContent><w:p> start, and resumes/flushes at outer
    </w:p> using an iterative traversal stack so paragraphs never interleave (§1.4, §2.2)."""
    ns_w = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    p_tag = f"{ns_w}p"
    skipped = {f"{ns_w}del", f"{ns_w}moveFrom", f"{ns_w}instrText"}
    root = strict_xml_fromstring(xml_fragment)
    emitted: list[str] = []
    p_stack: list[list[str]] = []

    def flush_buf(buf: list[str]) -> None:
        if not buf:
            return
        cleaned = filter_hygiene("".join(buf)).strip(TRIM_WS)
        buf.clear()
        if cleaned != "":
            emitted.append(cleaned)

    stack: list[tuple[str, ET.Element]] = [("enter", root)]
    while stack:
        action, el = stack.pop()
        if action == "exit_p":
            flush_buf(p_stack.pop())
            continue
        if el.tag in skipped:
            continue
        if el.tag == p_tag:
            if p_stack:
                flush_buf(p_stack[-1])
            p_stack.append([])
            stack.append(("exit_p", el))
            for ch in reversed(list(el)):
                stack.append(("enter", ch))
            continue
        if p_stack:
            cur = p_stack[-1]
            if el.tag == f"{ns_w}t":
                cur.append(el.text or "")
                continue
            if el.tag == f"{ns_w}tab":
                cur.append("\t")
                continue
            if el.tag in (f"{ns_w}br", f"{ns_w}cr"):
                cur.append("\n")
                continue
            if el.tag == f"{ns_w}noBreakHyphen":
                cur.append("-")
                continue
            if el.tag == f"{ns_w}softHyphen":
                cur.append("\u00ad")
                continue
            if el.tag == f"{ns_w}sym":
                continue
        for ch in reversed(list(el)):
            stack.append(("enter", ch))
    return emitted


def decode_docx_paragraph_xml(p_xml: str) -> str | None:
    paras = decode_docx_paragraphs_xml(p_xml)
    return paras[0] if paras else None


def check_xml_depth_1based(xml_text: str, max_object_depth: int) -> int:
    return verify_strict_xml_and_depth(xml_text, max_object_depth=max_object_depth)


HTML5_ENTITIES = html.entities.html5
MAX_ENTITY_LEN = max(len(k) for k in HTML5_ENTITIES)


def ascii_lower_ch(ch: str) -> str:
    o = ord(ch)
    return chr(o + 32) if 65 <= o <= 90 else ch


def ascii_lower(s: str) -> str:
    return "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)


def is_ascii_alpha(ch: str) -> bool:
    o = ord(ch)
    return (65 <= o <= 90) or (97 <= o <= 122)


def is_ascii_alnum(ch: str) -> bool:
    o = ord(ch)
    return (48 <= o <= 57) or (65 <= o <= 90) or (97 <= o <= 122)


def decode_numeric_ref(cp: int) -> str:
    if cp == 0 or cp > 0x10FFFF or (0xD800 <= cp <= 0xDFFF):
        return "\ufffd"
    if 0x80 <= cp <= 0x9F:
        try:
            return bytes([cp]).decode("cp1252")
        except UnicodeDecodeError:
            return chr(cp)
    return chr(cp)


def ascii_hex_val(ch: str) -> int:
    o = ord(ch)
    if 48 <= o <= 57:
        return o - 48
    if 97 <= o <= 102:
        return o - 87
    if 65 <= o <= 70:
        return o - 55
    return -1


def consume_charref(src: str, pos: int, in_attr: bool) -> tuple[str, int]:
    """Consume character reference starting at src[pos] == '&' using strict ASCII digits and saturating accumulation."""
    n = len(src)
    if pos + 1 >= n or src[pos + 1] in ("\t", "\n", "\f", " ", "<", "&"):
        return "&", pos + 1
    if src[pos + 1] == "#":
        j = pos + 2
        is_hex = False
        if j < n and src[j] in ("x", "X"):
            is_hex = True
            j += 1
        cp = 0
        has_digit = False
        base = 16 if is_hex else 10
        while j < n:
            ch = src[j]
            d = ascii_hex_val(ch) if is_hex else (ord(ch) - 48 if "0" <= ch <= "9" else -1)
            if d < 0:
                break
            has_digit = True
            cp = cp * base + d
            if cp > 0x110000:
                cp = 0x110000
            j += 1
        if not has_digit:
            return src[pos:j], j
        if j < n and src[j] == ";":
            j += 1
        return decode_numeric_ref(cp), j

    max_end = min(n, pos + 1 + MAX_ENTITY_LEN)
    matched_key = ""
    for end_idx in range(max_end, pos + 1, -1):
        cand = src[pos + 1 : end_idx]
        if cand in HTML5_ENTITIES:
            matched_key = cand
            break
    if not matched_key:
        return "&", pos + 1
    after = pos + 1 + len(matched_key)
    if in_attr and not matched_key.endswith(";") and after < n and (src[after] == "=" or is_ascii_alnum(src[after])):
        return "&", pos + 1
    return HTML5_ENTITIES[matched_key], after


@dataclass
class TagTok:
    is_end: bool
    name: str
    self_closing: bool = False
    attrs: list[tuple[str, str]] = field(default_factory=list)

    def attr_dict(self) -> dict[str, str]:
        return dict(self.attrs)


@dataclass
class DomNode:
    nid: int
    kind: str  # "doc", "frag", "el", "text", "comment"
    name: str = ""
    ns: str = "html"
    attrs: list[tuple[str, str]] = field(default_factory=list)
    parent: DomNode | None = None
    children: list[DomNode] = field(default_factory=list)
    template_frag: DomNode | None = None
    dom_depth: int = 0
    closed_sub_height: int = 0


@dataclass
class _FmtEntry:
    is_marker: bool
    scope_id: int
    el: DomNode | None = None
    tag: TagTok | None = None
    prev: _FmtEntry | None = None
    next: _FmtEntry | None = None
    tag_prev: _FmtEntry | None = None
    tag_next: _FmtEntry | None = None
    alive: bool = True


def parse_tag_tail(src: str, pos: int, is_end: bool, initial_name: str) -> tuple[TagTok | None, int]:
    """Parse remaining tag name (if pos is still in name) or attributes starting at pos.
    Returns (None, len(src)) if EOF is reached inside the tag before '>'."""
    n = len(src)
    attrs: list[tuple[str, str]] = []
    seen_attr_names: set[str] = set()
    self_closing = False

    while pos < n:
        while pos < n and src[pos] in ("\t", "\n", "\f", " "):
            pos += 1
        if pos >= n:
            return None, n
        ch = src[pos]
        if ch == ">":
            return TagTok(is_end=is_end, name=initial_name, self_closing=self_closing, attrs=attrs), pos + 1
        if ch == "/":
            pos += 1
            if pos >= n:
                return None, n
            if src[pos] == ">":
                return TagTok(is_end=is_end, name=initial_name, self_closing=True, attrs=attrs), pos + 1
            continue

        # Attribute name (note: leading '=' is part of attr name when unexpected)
        aname_chars: list[str] = [ascii_lower_ch(ch)]
        pos += 1
        while pos < n and src[pos] not in ("\t", "\n", "\f", " ", "/", ">", "="):
            aname_chars.append(ascii_lower_ch(src[pos]))
            pos += 1
        if pos >= n:
            return None, n
        aname = "".join(aname_chars)

        while pos < n and src[pos] in ("\t", "\n", "\f", " "):
            pos += 1
        if pos >= n:
            return None, n
        aval = ""
        if src[pos] == "=":
            pos += 1
            while pos < n and src[pos] in ("\t", "\n", "\f", " "):
                pos += 1
            if pos >= n:
                return None, n
            q = src[pos]
            if q in ('"', "'"):
                pos += 1
                vchars: list[str] = []
                while pos < n and src[pos] != q:
                    if src[pos] == "&":
                        dec, pos = consume_charref(src, pos, True)
                        vchars.append(dec)
                    else:
                        vchars.append(src[pos])
                        pos += 1
                if pos >= n:
                    return None, n
                pos += 1  # consume closing quote
                aval = "".join(vchars)
            elif q == ">":
                if not is_end and aname not in seen_attr_names:
                    seen_attr_names.add(aname)
                    attrs.append((aname, ""))
                return TagTok(is_end=is_end, name=initial_name, self_closing=self_closing, attrs=attrs), pos + 1
            else:
                vchars = []
                while pos < n and src[pos] not in ("\t", "\n", "\f", " ", ">"):
                    if src[pos] == "&":
                        dec, pos = consume_charref(src, pos, True)
                        vchars.append(dec)
                    else:
                        vchars.append(src[pos])
                        pos += 1
                if pos >= n:
                    return None, n
                aval = "".join(vchars)

        if not is_end and aname not in seen_attr_names:
            seen_attr_names.add(aname)
            attrs.append((aname, aval))

    return None, n


def _build_quirky_public_prefixes() -> tuple[str, ...]:
    out: list[str] = [
        "+//silmaril//dtd html pro v0r11 19970101//",
        "-//advasoft ltd//dtd html 3.0 aswedit + extensions//",
        "-//as//dtd html 3.0 aswedit + extensions//",
        "-//metrius//dtd metrius presentational//",
        "-//softquad software//dtd hotmetal pro 6.0::19990601::extensions to html 4.0//",
        "-//softquad//dtd hotmetal pro 4.0::19971010::extensions to html 4.0//",
        "-//spyglass//dtd html 2.0 extended//",
        "-//sq//dtd html 2.0 hotmetal + extensions//",
        "-//w3o//dtd w3 html 3.0//",
    ]
    for sfx in (
        "2.0 level 1", "2.0 level 2", "2.0 strict level 1", "2.0 strict level 2", "2.0 strict", "2.0",
        "2.1e", "3.0", "3.2 final", "3.2", "3",
        "level 0", "level 1", "level 2", "level 3",
        "strict level 0", "strict level 1", "strict level 2", "strict level 3", "strict", "",
    ):
        out.append(f"-//ietf//dtd html{(' ' + sfx) if sfx else ''}//")
    for ver in ("2.0", "3.0"):
        for kind in ("html strict", "html", "tables"):
            out.append(f"-//microsoft//dtd internet explorer {ver} {kind}//")
    for kind in ("html", "strict html"):
        out.append(f"-//netscape comm. corp.//dtd {kind}//")
    for kind in ("html 2.0", "html extended 1.0", "html extended relaxed 1.0"):
        out.append(f"-//o'reilly and associates//dtd {kind}//")
    for kind in ("hotjava html", "hotjava strict html"):
        out.append(f"-//sun microsystems corp.//dtd {kind}//")
    for kind in (
        "html 3 1995-03-24", "html 3.2 draft", "html 3.2 final", "html 3.2", "html 3.2s draft",
        "html 4.0 frameset", "html 4.0 transitional",
        "html experimental 19960712", "html experimental 970421", "w3 html",
    ):
        out.append(f"-//w3c//dtd {kind}//")
    for kind in ("mozilla html 2.0", "mozilla html"):
        out.append(f"-//webtechs//dtd {kind}//")
    return tuple(out)


QUIRKY_PUBLIC_PREFIXES = _build_quirky_public_prefixes()
QUIRKY_PUBLIC_EXACT = frozenset({"-//w3o//dtd w3 html strict 3.0//en//", "-/w3c/dtd html 4.0 transitional/en", "html"})
QUIRKY_SYSTEM_EXACT = "http://www.ibm.com/data/dtd/v11/ibmxhtml1-transitional.dtd"
HTML401_MISSING_SYS_PREFIXES = ("-//w3c//dtd html 4.01 frameset//", "-//w3c//dtd html 4.01 transitional//")


def is_quirky_doctype(dt_name: str | None, pub_id: str | None, sys_id: str | None, force_quirks: bool) -> bool:
    if force_quirks or dt_name != "html":
        return True
    if pub_id is not None:
        pl = ascii_lower(pub_id)
        if pl in QUIRKY_PUBLIC_EXACT or pl.startswith(QUIRKY_PUBLIC_PREFIXES):
            return True
        if sys_id is None and pl.startswith(HTML401_MISSING_SYS_PREFIXES):
            return True
    if sys_id is not None and ascii_lower(sys_id) == QUIRKY_SYSTEM_EXACT:
        return True
    return False


def parse_doctype(src: str, pos: int) -> tuple[tuple[str | None, str | None, str | None, bool], int]:
    """Parse DOCTYPE token starting immediately after '<!DOCTYPE' using exact HTML5 DOCTYPE states."""
    n = len(src)
    dt_name: list[str] | None = None
    pub_id: list[str] | None = None
    sys_id: list[str] | None = None
    force_quirks = False
    quote = ""
    st = "doctype"

    def finish(next_pos: int) -> tuple[tuple[str | None, str | None, str | None, bool], int]:
        return (
            "".join(dt_name) if dt_name is not None else None,
            "".join(pub_id) if pub_id is not None else None,
            "".join(sys_id) if sys_id is not None else None,
            force_quirks,
        ), next_pos

    while pos < n:
        ch = src[pos]
        if st == "doctype":
            if ch in ("\t", "\n", "\f", " "):
                pos += 1
            st = "before_name"
        elif st == "before_name":
            if ch in ("\t", "\n", "\f", " "):
                pos += 1
            elif ch == ">":
                force_quirks = True
                return finish(pos + 1)
            else:
                dt_name = [ascii_lower_ch(ch)]
                pos += 1
                st = "name"
        elif st == "name":
            if ch in ("\t", "\n", "\f", " "):
                pos += 1
                st = "after_name"
            elif ch == ">":
                return finish(pos + 1)
            else:
                assert dt_name is not None
                dt_name.append(ascii_lower_ch(ch))
                pos += 1
        elif st == "after_name":
            if ch in ("\t", "\n", "\f", " "):
                pos += 1
            elif ch == ">":
                return finish(pos + 1)
            elif pos + 6 <= n and ascii_lower(src[pos : pos + 6]) == "public":
                pos += 6
                st = "after_pub_kw"
            elif pos + 6 <= n and ascii_lower(src[pos : pos + 6]) == "system":
                pos += 6
                st = "after_sys_kw"
            else:
                force_quirks = True
                st = "bogus"
        elif st in ("after_pub_kw", "before_pub_id"):
            if ch in ("\t", "\n", "\f", " "):
                pos += 1
                st = "before_pub_id"
            elif ch in ('"', "'"):
                quote = ch
                pub_id = []
                pos += 1
                st = "pub_id_q"
            elif ch == ">":
                force_quirks = True
                return finish(pos + 1)
            else:
                force_quirks = True
                st = "bogus"
        elif st == "pub_id_q":
            if ch == quote:
                pos += 1
                st = "after_pub_id"
            elif ch == ">":
                force_quirks = True
                return finish(pos + 1)
            else:
                assert pub_id is not None
                pub_id.append(ch)
                pos += 1
        elif st in ("after_pub_id", "between"):
            if ch in ("\t", "\n", "\f", " "):
                pos += 1
                st = "between"
            elif ch == ">":
                return finish(pos + 1)
            elif ch in ('"', "'"):
                quote = ch
                sys_id = []
                pos += 1
                st = "sys_id_q"
            else:
                force_quirks = True
                st = "bogus"
        elif st in ("after_sys_kw", "before_sys_id"):
            if ch in ("\t", "\n", "\f", " "):
                pos += 1
                st = "before_sys_id"
            elif ch in ('"', "'"):
                quote = ch
                sys_id = []
                pos += 1
                st = "sys_id_q"
            elif ch == ">":
                force_quirks = True
                return finish(pos + 1)
            else:
                force_quirks = True
                st = "bogus"
        elif st == "sys_id_q":
            if ch == quote:
                pos += 1
                st = "after_sys_id"
            elif ch == ">":
                force_quirks = True
                return finish(pos + 1)
            else:
                assert sys_id is not None
                sys_id.append(ch)
                pos += 1
        elif st == "after_sys_id":
            if ch in ("\t", "\n", "\f", " "):
                pos += 1
            elif ch == ">":
                return finish(pos + 1)
            else:
                # HTML5 after-DOCTYPE-system-identifier transitions to bogus DOCTYPE WITHOUT setting force_quirks!
                st = "bogus"
        else:
            # bogus DOCTYPE state: consume until '>' preserving existing force_quirks flag
            if ch == ">":
                return finish(pos + 1)
            pos += 1

    if st != "bogus":
        force_quirks = True
    return finish(n)


def parse_comment(src: str, pos: int) -> tuple[str, int]:
    """Parse HTML comment starting immediately after '<!--' using exact 6-state HTML5 comment transitions."""
    n = len(src)
    chars: list[str] = []
    st = "start"
    while pos < n:
        ch = src[pos]
        if st == "start":
            if ch == "-":
                st = "start_dash"
                pos += 1
            elif ch == ">":
                return "", pos + 1
            else:
                st = "comment"
        elif st == "start_dash":
            if ch == "-":
                st = "end"
                pos += 1
            elif ch == ">":
                return "", pos + 1
            else:
                chars.append("-")
                st = "comment"
        elif st == "comment":
            if ch == "-":
                st = "end_dash"
            else:
                chars.append(ch)
            pos += 1
        elif st == "end_dash":
            if ch == "-":
                st = "end"
                pos += 1
            else:
                chars.append("-")
                st = "comment"
        elif st == "end":
            if ch == ">":
                return "".join(chars), pos + 1
            if ch == "!":
                st = "end_bang"
                pos += 1
            elif ch == "-":
                chars.append("-")
                pos += 1
            else:
                chars.append("--")
                st = "comment"
        else:
            # end_bang
            if ch == "-":
                chars.append("--!")
                st = "end_dash"
                pos += 1
            elif ch == ">":
                return "".join(chars), pos + 1
            else:
                chars.append("--!")
                st = "comment"
    return "".join(chars), n


VOID_ELEMENTS = frozenset(
    {"area", "base", "basefont", "bgsound", "br", "col", "embed", "frame", "hr", "img", "input", "keygen", "link", "meta", "param", "source", "track", "wbr"}
)
HEADING_ELEMENTS = frozenset({"h1", "h2", "h3", "h4", "h5", "h6"})
FORMATTING_ELEMENTS = frozenset({"a", "b", "big", "code", "em", "font", "i", "nobr", "s", "small", "strike", "strong", "tt", "u"})
HTML_DEFAULT_SCOPE = frozenset({"applet", "caption", "html", "table", "td", "th", "marquee", "object", "template"})
TABLE_SCOPE = frozenset({"html", "table", "template"})
CURSORY_IMPLIED = frozenset({"dd", "dt", "li", "option", "optgroup", "p", "rb", "rp", "rt", "rtc"})
THOROUGH_IMPLIED = CURSORY_IMPLIED | frozenset({"caption", "colgroup", "tbody", "td", "tfoot", "th", "thead", "tr"})
SPECIAL_HTML_TAGS = frozenset(
    {
        "address", "applet", "area", "article", "aside", "base", "basefont", "bgsound", "blockquote", "body",
        "br", "button", "caption", "center", "col", "colgroup", "dd", "details", "dir", "div", "dl", "dt", "embed",
        "fieldset", "figcaption", "figure", "footer", "form", "frame", "frameset", "h1", "h2", "h3", "h4", "h5",
        "h6", "head", "header", "hgroup", "hr", "html", "iframe", "img", "input", "isindex", "li", "link",
        "listing", "main", "marquee", "menu", "meta", "nav", "noembed", "noframes", "noscript",
        "object", "ol", "p", "param", "plaintext", "pre", "script", "section", "select", "source", "style",
        "summary", "table", "tbody", "td", "template", "textarea", "tfoot", "th", "thead", "title", "tr", "track",
        "ul", "wbr", "xmp",
    }
)
P_CLOSING_BLOCKS = frozenset(
    {
        "address", "article", "aside", "blockquote", "center", "details", "dialog", "dir", "div", "dl",
        "fieldset", "figcaption", "figure", "footer", "header", "hgroup", "main", "menu", "nav", "ol",
        "p", "search", "section", "summary", "ul",
    }
)
GENERIC_END_BLOCKS = frozenset(
    {
        "address", "article", "aside", "blockquote", "button", "center", "details", "dialog", "dir", "div",
        "dl", "fieldset", "figcaption", "figure", "footer", "header", "hgroup", "listing", "main", "menu",
        "nav", "ol", "pre", "search", "section", "summary", "ul",
    }
)
FOREIGN_BREAKOUT_TAGS = frozenset(
    {
        "b", "big", "blockquote", "body", "br", "center", "code", "dd", "div", "dl", "dt", "em", "embed",
        "h1", "h2", "h3", "h4", "h5", "h6", "head", "hr", "i", "img", "li", "listing", "menu", "meta",
        "nobr", "ol", "p", "pre", "ruby", "s", "small", "span", "strong", "strike", "sub", "sup",
        "table", "tt", "u", "ul", "var",
    }
)
MATHML_TEXT_INT = frozenset({"mi", "mo", "mn", "ms", "mtext"})
SVG_HTML_INT = frozenset({"foreignobject", "foreignObject", "desc", "title"})


def _is_special_dom_node(node: DomNode) -> bool:
    if node.ns == "html":
        return node.name in SPECIAL_HTML_TAGS
    if node.ns == "mathml":
        return node.name in MATHML_TEXT_INT or node.name == "annotation-xml"
    if node.ns == "svg":
        return node.name in SVG_HTML_INT
    return False


def _is_default_barrier_dom_node(node: DomNode) -> bool:
    if node.ns == "html":
        return node.name in HTML_DEFAULT_SCOPE
    if node.ns == "mathml":
        return node.name in MATHML_TEXT_INT or node.name == "annotation-xml"
    if node.ns == "svg":
        return node.name in SVG_HTML_INT
    return False


MODE_LANDMARK_HTML = frozenset(
    {
        "select",
        "td",
        "th",
        "tr",
        "tbody",
        "thead",
        "tfoot",
        "caption",
        "colgroup",
        "table",
        "template",
        "head",
        "body",
        "frameset",
        "html",
    }
)


class _IndexedOpenStack(list):  # type: ignore[type-arg]
    """O(1)-indexed stack of open HTML5 elements with suffix-only O(len - start_idx) updates
    (never scanning full position maps or tag dictionaries on local top-of-stack mutations)."""

    def __init__(self, on_pop_cb: object = None) -> None:
        super().__init__()
        self._on_pop_cb = on_pop_cb
        self.id_to_pos: dict[int, int] = {}
        self.html_pos: dict[str, list[int]] = {}
        self.any_lower_pos: dict[str, list[int]] = {}
        self.html_ns_pos: list[int] = []
        self.mode_landmarks: list[int] = []
        self.default_barriers: list[int] = []
        self.button_barriers: list[int] = []
        self.list_barriers: list[int] = []
        self.table_barriers: list[int] = []
        self.non_select_opts: list[int] = []
        self.special_pos: list[int] = []
        self.extra_special_pos: list[int] = []

    def _index_push(self, idx: int, node: DomNode) -> None:
        self.id_to_pos[node.nid] = idx
        lname = node.name if node.ns == "html" else ascii_lower(node.name)
        self.any_lower_pos.setdefault(lname, []).append(idx)
        if node.ns == "html":
            self.html_ns_pos.append(idx)
            self.html_pos.setdefault(node.name, []).append(idx)
            if node.name in MODE_LANDMARK_HTML:
                self.mode_landmarks.append(idx)
            if node.name == "button":
                self.button_barriers.append(idx)
            elif node.name in ("ol", "ul"):
                self.list_barriers.append(idx)
            if node.name in TABLE_SCOPE:
                self.table_barriers.append(idx)
            if node.name not in ("optgroup", "option"):
                self.non_select_opts.append(idx)
        else:
            self.non_select_opts.append(idx)
        if _is_default_barrier_dom_node(node):
            self.default_barriers.append(idx)
        if _is_special_dom_node(node):
            self.special_pos.append(idx)
            if not (node.ns == "html" and node.name in ("address", "div", "p")):
                self.extra_special_pos.append(idx)

    def _index_pop(self, idx: int, node: DomNode, notify_closed: bool = True) -> None:
        self.id_to_pos.pop(node.nid, None)
        lname = node.name if node.ns == "html" else ascii_lower(node.name)
        aplist = self.any_lower_pos.get(lname)
        if aplist and aplist[-1] == idx:
            aplist.pop()
            if not aplist:
                del self.any_lower_pos[lname]
        if node.ns == "html":
            if self.html_ns_pos and self.html_ns_pos[-1] == idx:
                self.html_ns_pos.pop()
            plist = self.html_pos.get(node.name)
            if plist and plist[-1] == idx:
                plist.pop()
                if not plist:
                    del self.html_pos[node.name]
            if node.name in MODE_LANDMARK_HTML and self.mode_landmarks and self.mode_landmarks[-1] == idx:
                self.mode_landmarks.pop()
            if node.name == "button" and self.button_barriers and self.button_barriers[-1] == idx:
                self.button_barriers.pop()
            elif node.name in ("ol", "ul") and self.list_barriers and self.list_barriers[-1] == idx:
                self.list_barriers.pop()
            if node.name in TABLE_SCOPE and self.table_barriers and self.table_barriers[-1] == idx:
                self.table_barriers.pop()
            if node.name not in ("optgroup", "option") and self.non_select_opts and self.non_select_opts[-1] == idx:
                self.non_select_opts.pop()
        else:
            if self.non_select_opts and self.non_select_opts[-1] == idx:
                self.non_select_opts.pop()
        if self.default_barriers and self.default_barriers[-1] == idx:
            self.default_barriers.pop()
        if self.special_pos and self.special_pos[-1] == idx:
            self.special_pos.pop()
        if self.extra_special_pos and self.extra_special_pos[-1] == idx:
            self.extra_special_pos.pop()
        if notify_closed and self._on_pop_cb is not None:
            self._on_pop_cb(node)  # type: ignore[operator]

    def _pop_raw_no_notify(self) -> DomNode:
        idx = len(self) - 1
        node: DomNode = super().pop()
        self._index_pop(idx, node, notify_closed=False)
        return node

    def __contains__(self, item: object) -> bool:
        return isinstance(item, DomNode) and item.nid in self.id_to_pos

    def append(self, node: DomNode) -> None:
        idx = len(self)
        super().append(node)
        self._index_push(idx, node)

    def pop(self, index: int = -1) -> DomNode:  # type: ignore[override]
        if index in (-1, len(self) - 1):
            idx = len(self) - 1
            node: DomNode = super().pop()
            self._index_pop(idx, node, notify_closed=True)
            return node
        real_idx = index if index >= 0 else len(self) + index
        after_tail: list[DomNode] = [self._pop_raw_no_notify() for _ in range(len(self) - 1 - real_idx)]
        after_tail.reverse()
        target_node = self.pop()
        for n in after_tail:
            self.append(n)
        return target_node

    def __delitem__(self, key: int | slice) -> None:  # type: ignore[override]
        if isinstance(key, slice):
            start, stop, step = key.indices(len(self))
            if step == 1:
                if stop == len(self):
                    while len(self) > start:
                        self.pop()
                    return
                if start >= stop:
                    return
                after_tail = [self._pop_raw_no_notify() for _ in range(len(self) - stop)]
                after_tail.reverse()
                while len(self) > start:
                    self.pop()
                for n in after_tail:
                    self.append(n)
                return
            kept = [super().__getitem__(i) for i in range(len(self)) if i not in set(range(start, stop, step))]
            while len(self) > 0:
                self._pop_raw_no_notify()
            for n in kept:
                self.append(n)
            return
        real_idx = key if key >= 0 else len(self) + key
        if real_idx == len(self) - 1:
            self.pop()
            return
        self.pop(real_idx)

    def __setitem__(self, key: int | slice, val: object) -> None:  # type: ignore[override]
        if isinstance(key, int):
            real_idx = key if key >= 0 else len(self) + key
            self[real_idx : real_idx + 1] = [val]  # type: ignore[list-item]
            return
        start, stop, step = key.indices(len(self))
        vals = list(val)  # type: ignore[call-overload]
        if step == 1:
            after_tail = [self._pop_raw_no_notify() for _ in range(len(self) - stop)]
            after_tail.reverse()
            new_nids = {n.nid for n in vals}
            while len(self) > start:
                idx_top = len(self) - 1
                old_top: DomNode = super().pop()
                self._index_pop(idx_top, old_top, notify_closed=(old_top.nid not in new_nids))
            for n in vals:
                self.append(n)
            for n in after_tail:
                self.append(n)
            return
        super().__setitem__(key, vals)
        snap = list(super().__iter__())
        super().clear()
        self.id_to_pos.clear()
        self.html_pos.clear()
        self.any_lower_pos.clear()
        self.html_ns_pos.clear()
        self.mode_landmarks.clear()
        self.default_barriers.clear()
        self.button_barriers.clear()
        self.list_barriers.clear()
        self.table_barriers.clear()
        self.non_select_opts.clear()
        self.special_pos.clear()
        self.extra_special_pos.clear()
        for n in snap:
            self.append(n)

    def insert(self, index: int, node: DomNode) -> None:  # type: ignore[override]
        real_idx = max(0, min(len(self), index if index >= 0 else len(self) + index))
        if real_idx == len(self):
            self.append(node)
            return
        after_tail = [self._pop_raw_no_notify() for _ in range(len(self) - real_idx)]
        after_tail.reverse()
        self.append(node)
        for n in after_tail:
            self.append(n)

    def remove(self, node: DomNode) -> None:  # type: ignore[override]
        pos = self.id_to_pos.get(node.nid)
        if pos is None:
            raise ValueError("DomNode not in _IndexedOpenStack")
        del self[pos]

    def last_html_pos(self, name: str) -> int:
        plist = self.html_pos.get(name)
        return plist[-1] if plist else -1

    def last_any_lower_pos(self, lname: str) -> int:
        plist = self.any_lower_pos.get(lname)
        return plist[-1] if plist else -1

    def last_barrier_pos(self, mode: str) -> int:
        if mode == "table":
            return self.table_barriers[-1] if self.table_barriers else -1
        dpos = self.default_barriers[-1] if self.default_barriers else -1
        if mode == "button":
            bpos = self.button_barriers[-1] if self.button_barriers else -1
            return dpos if dpos >= bpos else bpos
        if mode == "list":
            lpos = self.list_barriers[-1] if self.list_barriers else -1
            return dpos if dpos >= lpos else lpos
        return dpos


class Html5DocumentParser:
    def __init__(self, max_object_depth: int | None = None) -> None:
        self._next_id = 1
        self.max_object_depth = max_object_depth
        self._discarding_body = False
        self._body_doomed_if_kept = False
        self.doc = self._make_node("doc")
        self.mode = "initial"
        self.orig_mode: str | None = None
        self.template_modes: list[str] = []
        self.open_elems: _IndexedOpenStack = _IndexedOpenStack(on_pop_cb=self._on_open_elem_closed)
        self._fmt_head: _FmtEntry | None = None
        self._fmt_tail: _FmtEntry | None = None
        self._fmt_scope_id: int = 0
        self._fmt_by_nid: dict[int, _FmtEntry] = {}
        self._fmt_key_buckets: list[dict[tuple[str, tuple[tuple[str, str], ...]], list[_FmtEntry]]] = [{}]
        self._fmt_tag_tails: list[dict[str, _FmtEntry]] = [{}]
        self._fmt_all_live_nids: set[int] = set()
        self._open_fmt_heap: list[tuple[int, int]] = []
        self.head_elem: DomNode | None = None
        self.form_elem: DomNode | None = None
        self._frameset_ok = True
        self.quirks = False
        self.ignore_lf = False
        self.foster_parenting = False
        self.pending_table_text: list[str] = []
        self._dispatch_stack: list[tuple[str, object, object, object]] = []
        self.tok_state = "DATA"
        self.last_start_tag = ""

    @property
    def frameset_ok(self) -> bool:
        return self._frameset_ok

    @frameset_ok.setter
    def frameset_ok(self, val: bool) -> None:
        self._frameset_ok = val
        if not val and self._body_doomed_if_kept and self.max_object_depth is not None:
            raise ControlFailure(f"limit_exceeded: max_object_depth (>{self.max_object_depth})")

    def _min_open_live_fmt_pos(self) -> int:
        while self._open_fmt_heap:
            spos, fnid = self._open_fmt_heap[0]
            if fnid not in self._fmt_all_live_nids:
                heapq.heappop(self._open_fmt_heap)
                continue
            cur_pos = self.open_elems.id_to_pos.get(fnid, -1)
            if cur_pos < 0:
                heapq.heappop(self._open_fmt_heap)
                continue
            if cur_pos != spos:
                heapq.heapreplace(self._open_fmt_heap, (cur_pos, fnid))
                continue
            return cur_pos
        return -1

    def _check_unmovable_open_depth(self, node: DomNode) -> None:
        """If `node` is placed on `open_elems` at or below every live active-formatting element currently on
        `open_elems`, no future adoption-agency step can ever reparent `node` or its ancestors."""
        if self.max_object_depth is None or node.dom_depth <= self.max_object_depth:
            return
        min_fpos = self._min_open_live_fmt_pos()
        if min_fpos >= 0:
            npos = self.open_elems.id_to_pos.get(node.nid, len(self.open_elems))
            if min_fpos < npos:
                return
        in_del_body = (
            self._frameset_ok
            and len(self.open_elems) >= 2
            and self.open_elems[1].ns == "html"
            and self.open_elems[1].name == "body"
        )
        if in_del_body:
            self._body_doomed_if_kept = True
        else:
            raise ControlFailure(f"limit_exceeded: max_object_depth ({node.dom_depth} > {self.max_object_depth})")

    def _on_open_elem_closed(self, node: DomNode) -> None:
        if self._discarding_body or node.kind != "el":
            return
        if node.closed_sub_height < 1:
            node.closed_sub_height = 1
        p = node.parent
        if p is self.doc:
            min_self_depth = 1
        elif p is not None and p.parent is self.doc:
            min_self_depth = 2
        else:
            min_self_depth = 3
        min_final_depth = (min_self_depth - 1) + node.closed_sub_height

        # Propagate closed subtree height to parent in O(1)
        if p is not None and p.kind == "frag":
            if node.closed_sub_height > p.closed_sub_height:
                p.closed_sub_height = node.closed_sub_height
            p = p.parent
        if p is not None and p.kind == "el":
            cand_h = 1 + node.closed_sub_height
            if cand_h > p.closed_sub_height:
                p.closed_sub_height = cand_h

        if self.max_object_depth is not None and min_final_depth > self.max_object_depth:
            in_del_body = self._frameset_ok and (
                (len(self.open_elems) >= 2 and self.open_elems[1].ns == "html" and self.open_elems[1].name == "body")
                or (node.ns == "html" and node.name == "body")
            )
            if in_del_body:
                self._body_doomed_if_kept = True
            else:
                raise ControlFailure(f"limit_exceeded: max_object_depth ({min_final_depth} > {self.max_object_depth})")

    def _make_node(self, kind: str, name: str = "", ns: str = "html", attrs: list[tuple[str, str]] | None = None) -> DomNode:
        nid = self._next_id
        self._next_id += 1
        node = DomNode(
            nid=nid,
            kind=kind,
            name=name,
            ns=ns,
            attrs=list(attrs) if attrs else [],
            closed_sub_height=1 if kind == "el" else 0,
        )
        if kind == "el" and ns == "html" and name == "template":
            frag = DomNode(nid=self._next_id, kind="frag")
            self._next_id += 1
            frag.parent = node
            node.children.append(frag)
            node.template_frag = frag
        return node

    def _is_special(self, node: DomNode) -> bool:
        return _is_special_dom_node(node)

    def _is_default_scope_barrier(self, node: DomNode) -> bool:
        return _is_default_barrier_dom_node(node)

    def _is_mathml_ann_html_int(self, node: DomNode) -> bool:
        if node.ns == "mathml" and node.name == "annotation-xml":
            enc = ascii_lower(dict(node.attrs).get("encoding", ""))
            return enc in ("text/html", "application/xhtml+xml")
        return False

    def adjusted_not_html_ns(self) -> bool:
        return bool(self.open_elems) and self.open_elems[-1].ns != "html"

    def _in_scope(self, target_name: str, mode: str = "default") -> bool:
        tpos = self.open_elems.last_html_pos(target_name)
        if tpos < 0:
            return False
        if mode == "select":
            ns_opts = self.open_elems.non_select_opts
            if target_name in ("optgroup", "option"):
                return (not ns_opts) or (ns_opts[-1] < tpos)
            return bool(ns_opts) and ns_opts[-1] == tpos
        return tpos >= self.open_elems.last_barrier_pos(mode)

    def _in_scope_node(self, target: DomNode) -> bool:
        tpos = self.open_elems.id_to_pos.get(target.nid, -1)
        if tpos < 0:
            return False
        return tpos >= self.open_elems.last_barrier_pos("default")

    def _any_heading_in_scope(self) -> bool:
        hpos = max((self.open_elems.last_html_pos(h) for h in HEADING_ELEMENTS), default=-1)
        if hpos < 0:
            return False
        return hpos >= self.open_elems.last_barrier_pos("default")

    def _in_open_html(self, name: str) -> bool:
        return self.open_elems.last_html_pos(name) >= 0

    def _cur(self) -> DomNode:
        return self.open_elems[-1]

    def _cur_is_html(self, name: str) -> bool:
        return bool(self.open_elems) and self.open_elems[-1].ns == "html" and self.open_elems[-1].name == name

    def _detach_child(self, child: DomNode) -> None:
        p = child.parent
        if p is None:
            return
        ch_list = p.children
        if ch_list and ch_list[-1] is child:
            ch_list.pop()
        else:
            for k in range(len(ch_list) - 1, -1, -1):
                if ch_list[k] is child:
                    del ch_list[k]
                    break
        child.parent = None

    def _set_attached_dom_depth(self, parent: DomNode, child: DomNode) -> None:
        if child.kind != "el":
            return
        p_el = parent.parent if parent.kind == "frag" else parent
        child.dom_depth = 1 if (p_el is None or p_el.kind == "doc") else (p_el.dom_depth + 1)

    def _append_child(self, parent: DomNode, child: DomNode) -> None:
        if child.parent is not None:
            self._detach_child(child)
        if child.kind == "text" and parent.children and parent.children[-1].kind == "text":
            parent.children[-1].name += child.name
            return
        child.parent = parent
        self._set_attached_dom_depth(parent, child)
        parent.children.append(child)

    def _insert_before(self, parent: DomNode, sibling: DomNode, child: DomNode) -> None:
        if child.parent is not None:
            self._detach_child(child)
        idx = -1
        ch_list = parent.children
        for k in range(len(ch_list) - 1, -1, -1):
            if ch_list[k] is sibling:
                idx = k
                break
        if idx < 0:
            raise ValueError("sibling not in parent.children")
        if child.kind == "text" and idx > 0 and ch_list[idx - 1].kind == "text":
            ch_list[idx - 1].name += child.name
            return
        child.parent = parent
        self._set_attached_dom_depth(parent, child)
        ch_list.insert(idx, child)

    def _insert_appropriately(self, child: DomNode, override_target: DomNode | None = None) -> None:
        target = override_target if override_target is not None else self._cur()
        if self.foster_parenting and target.ns == "html" and target.name in ("table", "tbody", "tfoot", "thead", "tr"):
            tpl_pos = self.open_elems.last_html_pos("template")
            tbl_pos = self.open_elems.last_html_pos("table")
            if tpl_pos >= 0 and tpl_pos > tbl_pos:
                el = self.open_elems[tpl_pos]
                assert el.template_frag is not None
                self._append_child(el.template_frag, child)
                return
            if tbl_pos >= 0:
                el = self.open_elems[tbl_pos]
                if el.parent is not None:
                    self._insert_before(el.parent, el, child)
                else:
                    self._append_child(self.open_elems[tbl_pos - 1], child)
                return
            self._append_child(self.open_elems[0], child)
            return
        if target.ns == "html" and target.name == "template" and target.template_frag is not None:
            self._append_child(target.template_frag, child)
        else:
            self._append_child(target, child)

    def _insert_html_el(self, tag: TagTok, push: bool = True, ns: str = "html") -> DomNode:
        el = self._make_node("el", name=tag.name, ns=ns, attrs=tag.attrs)
        self._insert_appropriately(el)
        if push:
            self.open_elems.append(el)
            self._check_unmovable_open_depth(el)
        else:
            self._on_open_elem_closed(el)
        return el

    def _append_text(self, text: str) -> None:
        if not text:
            return
        tnode = self._make_node("text", name=text)
        self._insert_appropriately(tnode)

    def _append_comment(self, text: str, parent: DomNode | None = None) -> None:
        cnode = self._make_node("comment", name=text)
        if parent is not None:
            self._append_child(parent, cnode)
        else:
            self._insert_appropriately(cnode)

    def _gen_implied(self, thorough: bool = False, except_html: str | None = None) -> None:
        tset = THOROUGH_IMPLIED if thorough else CURSORY_IMPLIED
        while self.open_elems:
            top = self.open_elems[-1]
            if top.ns == "html" and top.name in tset and top.name != except_html:
                self.open_elems.pop()
            else:
                break

    def _pop_until_html(self, names: set[str] | frozenset[str]) -> None:
        while self.open_elems:
            n = self.open_elems.pop()
            if n.ns == "html" and n.name in names:
                break

    def _pop_until_current_html(self, names: set[str] | frozenset[str]) -> None:
        while self.open_elems and not (self.open_elems[-1].ns == "html" and self.open_elems[-1].name in names):
            self.open_elems.pop()

    def _close_p_in_button_scope(self) -> None:
        if self._in_scope("p", "button"):
            self._gen_implied(except_html="p")
            self._pop_until_html({"p"})

    def _fmt_append_raw_entry(self, ent: _FmtEntry) -> None:
        ent.prev = self._fmt_tail
        ent.next = None
        if self._fmt_tail is not None:
            self._fmt_tail.next = ent
        else:
            self._fmt_head = ent
        self._fmt_tail = ent

    def _fmt_insert_after_raw(self, anchor: _FmtEntry, ent: _FmtEntry) -> None:
        nxt = anchor.next
        ent.prev = anchor
        ent.next = nxt
        anchor.next = ent
        if nxt is not None:
            nxt.prev = ent
        else:
            self._fmt_tail = ent

    def _fmt_unlink_raw(self, ent: _FmtEntry) -> None:
        prv, nxt = ent.prev, ent.next
        if prv is not None:
            prv.next = nxt
        else:
            self._fmt_head = nxt
        if nxt is not None:
            nxt.prev = prv
        else:
            self._fmt_tail = prv
        ent.prev = ent.next = None

    def _fmt_tag_append(self, tname: str, ent: _FmtEntry) -> None:
        ttails = self._fmt_tag_tails[-1]
        old_tail = ttails.get(tname)
        ent.tag_prev = old_tail
        ent.tag_next = None
        if old_tail is not None:
            old_tail.tag_next = ent
        ttails[tname] = ent

    def _fmt_tag_unlink(self, tname: str, ent: _FmtEntry) -> None:
        ttails = self._fmt_tag_tails[-1]
        tp, tn = ent.tag_prev, ent.tag_next
        if tp is not None:
            tp.tag_next = tn
        if tn is not None:
            tn.tag_prev = tp
        elif ttails.get(tname) is ent:
            if tp is not None:
                ttails[tname] = tp
            else:
                del ttails[tname]
        ent.tag_prev = ent.tag_next = None

    def _push_fmt_marker(self) -> None:
        self._fmt_scope_id += 1
        self._fmt_append_raw_entry(_FmtEntry(is_marker=True, scope_id=self._fmt_scope_id))
        self._fmt_key_buckets.append({})
        self._fmt_tag_tails.append({})

    def _clear_fmt_to_marker(self) -> None:
        while self._fmt_tail is not None:
            cur = self._fmt_tail
            self._fmt_unlink_raw(cur)
            cur.alive = False
            if cur.is_marker:
                self._fmt_scope_id = max(0, self._fmt_scope_id - 1)
                break
            if cur.el is not None:
                self._fmt_all_live_nids.discard(cur.el.nid)
                self._fmt_by_nid.pop(cur.el.nid, None)
        if len(self._fmt_key_buckets) > 1:
            self._fmt_key_buckets.pop()
            self._fmt_tag_tails.pop()
        else:
            self._fmt_key_buckets[0].clear()
            self._fmt_tag_tails[0].clear()
            self._fmt_scope_id = 0

    def _push_fmt(self, el: DomNode, tag: TagTok) -> None:
        # Worst-case O(1) Noah's Ark clause via doubly-linked global + per-tag lists
        fkey = (tag.name, tuple(sorted(tag.attrs)))
        bucket = self._fmt_key_buckets[-1].setdefault(fkey, [])
        if len(bucket) >= 3:
            evicted = bucket.pop(0)
            evicted.alive = False
            assert evicted.el is not None
            self._fmt_all_live_nids.discard(evicted.el.nid)
            self._fmt_by_nid.pop(evicted.el.nid, None)
            self._fmt_unlink_raw(evicted)
            self._fmt_tag_unlink(tag.name, evicted)
        ent = _FmtEntry(is_marker=False, scope_id=self._fmt_scope_id, el=el, tag=tag)
        self._fmt_append_raw_entry(ent)
        self._fmt_tag_append(tag.name, ent)
        bucket.append(ent)
        self._fmt_all_live_nids.add(el.nid)
        self._fmt_by_nid[el.nid] = ent
        heapq.heappush(self._open_fmt_heap, (self.open_elems.id_to_pos.get(el.nid, 0), el.nid))

    def _fmt_remove_top_entry(self, ent: _FmtEntry) -> None:
        if not ent.alive or ent.is_marker:
            return
        ent.alive = False
        assert ent.el is not None and ent.tag is not None
        self._fmt_all_live_nids.discard(ent.el.nid)
        self._fmt_by_nid.pop(ent.el.nid, None)
        self._fmt_unlink_raw(ent)
        if ent.scope_id == self._fmt_scope_id:
            self._fmt_tag_unlink(ent.tag.name, ent)
            fkey = (ent.tag.name, tuple(sorted(ent.tag.attrs)))
            b = self._fmt_key_buckets[-1].get(fkey)
            if b and ent in b:
                b.remove(ent)
                if not b:
                    del self._fmt_key_buckets[-1][fkey]

    def _fmt_replace_entry_el(self, ent: _FmtEntry, new_el: DomNode) -> None:
        assert ent.el is not None
        old_nid = ent.el.nid
        self._fmt_all_live_nids.discard(old_nid)
        self._fmt_by_nid.pop(old_nid, None)
        ent.el = new_el
        self._fmt_all_live_nids.add(new_el.nid)
        self._fmt_by_nid[new_el.nid] = ent
        heapq.heappush(self._open_fmt_heap, (self.open_elems.id_to_pos.get(new_el.nid, 0), new_el.nid))

    def _find_top_fmt_entry(self, target_nid: int) -> _FmtEntry | None:
        ent = self._fmt_by_nid.get(target_nid)
        if ent is not None and ent.alive and not ent.is_marker and ent.scope_id == self._fmt_scope_id:
            return ent
        return None

    def _reconstruct_fmt(self) -> None:
        if self._body_doomed_if_kept and self._frameset_ok:
            return
        last = self._fmt_tail
        if last is None or last.is_marker or (last.el is not None and last.el in self.open_elems):
            return
        cur = last
        while cur.prev is not None and not cur.prev.is_marker and (cur.prev.el is None or cur.prev.el not in self.open_elems):
            cur = cur.prev
        while cur is not None:
            assert cur.tag is not None
            new_el = self._insert_html_el(cur.tag, push=True)
            self._fmt_replace_entry_el(cur, new_el)
            cur = cur.next

    def _adoption_agency(self, subject: str) -> None:
        if self._cur_is_html(subject) and self._cur().nid not in self._fmt_all_live_nids:
            self.open_elems.pop()
            return
        if subject not in self._fmt_tag_tails[-1]:
            self._any_other_end_in_body(subject)
            return
        for _ in range(8):
            fmt_ent = self._fmt_tag_tails[-1].get(subject)
            if fmt_ent is None or not fmt_ent.alive or fmt_ent.scope_id != self._fmt_scope_id:
                self._any_other_end_in_body(subject)
                return
            assert fmt_ent.el is not None and fmt_ent.tag is not None
            fmt_el, fmt_tag = fmt_ent.el, fmt_ent.tag
            if fmt_el not in self.open_elems:
                self._fmt_remove_top_entry(fmt_ent)
                return
            stack_idx = self.open_elems.id_to_pos[fmt_el.nid]
            if not self._in_scope_node(fmt_el):
                return
            sp_list = self.open_elems.special_pos
            sp_hi = bisect.bisect_right(sp_list, stack_idx)
            fb_idx = sp_list[sp_hi] if sp_hi < len(sp_list) else -1
            if fb_idx == -1:
                del self.open_elems[stack_idx:]
                self._fmt_remove_top_entry(fmt_ent)
                return
            furthest_block = self.open_elems[fb_idx]
            common_ancestor = self.open_elems[stack_idx - 1]
            bookmark_ent: _FmtEntry | None = None  # None means replace fmt_ent in place

            node_idx = fb_idx
            last_node = furthest_block
            inner = 0
            kept_reconstructed_rev: list[DomNode] = []
            while True:
                inner += 1
                node_idx -= 1
                node = self.open_elems[node_idx]
                if node is fmt_el:
                    break
                af_ent = self._find_top_fmt_entry(node.nid)
                if inner > 3 and af_ent is not None:
                    self._fmt_remove_top_entry(af_ent)
                    af_ent = None
                if af_ent is None:
                    continue
                assert af_ent.tag is not None
                n_tag = af_ent.tag
                new_el = self._make_node("el", name=n_tag.name, ns="html", attrs=n_tag.attrs)
                self._fmt_replace_entry_el(af_ent, new_el)
                kept_reconstructed_rev.append(new_el)
                node = new_el
                if last_node is furthest_block:
                    bookmark_ent = af_ent
                self._append_child(node, last_node)
                last_node = node

            self._insert_appropriately(last_node, override_target=common_ancestor)
            new_fmt_el = self._make_node("el", name=fmt_tag.name, ns="html", attrs=fmt_tag.attrs)
            if furthest_block.children:
                moved_children = furthest_block.children
                furthest_block.children = []
                max_moved_h = 0
                for ch in moved_children:
                    ch.parent = None
                    if ch.kind == "frag" and ch.closed_sub_height > max_moved_h:
                        max_moved_h = ch.closed_sub_height
                    elif ch.kind == "el" and ch.closed_sub_height > max_moved_h and ch.nid not in self.open_elems.id_to_pos:
                        max_moved_h = ch.closed_sub_height
                    self._append_child(new_fmt_el, ch)
                if max_moved_h > 0:
                    new_fmt_el.closed_sub_height = 1 + max_moved_h
                furthest_block.closed_sub_height = 1
            self._append_child(furthest_block, new_fmt_el)

            if bookmark_ent is None:
                self._fmt_replace_entry_el(fmt_ent, new_fmt_el)
            else:
                self._fmt_unlink_raw(fmt_ent)
                self._fmt_insert_after_raw(bookmark_ent, fmt_ent)
                self._fmt_replace_entry_el(fmt_ent, new_fmt_el)

            kept_reconstructed_rev.reverse()
            self.open_elems[stack_idx : fb_idx + 1] = [*kept_reconstructed_rev, furthest_block, new_fmt_el]

    def _any_other_end_in_body(self, tname: str) -> None:
        tpos = self.open_elems.last_html_pos(tname)
        if tpos < 0:
            return
        sp_pos = self.open_elems.special_pos[-1] if self.open_elems.special_pos else -1
        if sp_pos > tpos:
            return
        self._gen_implied(except_html=tname)
        tpos_after = self.open_elems.last_html_pos(tname)
        if tpos_after >= 0:
            del self.open_elems[tpos_after:]

    def _reset_insertion_mode(self) -> None:
        for i in reversed(self.open_elems.mode_landmarks):
            last = i == 0
            el = self.open_elems[i]
            nm = el.name
            if nm == "select":
                tpl_list = self.open_elems.html_pos.get("template", [])
                tbl_list = self.open_elems.html_pos.get("table", [])
                ti = bisect.bisect_left(tpl_list, i) - 1
                bi = bisect.bisect_left(tbl_list, i) - 1
                tpl_anc = tpl_list[ti] if ti >= 0 else -1
                tbl_anc = tbl_list[bi] if bi >= 0 else -1
                self.mode = "in_select_in_table" if tbl_anc > tpl_anc else "in_select"
                return
            if nm in ("td", "th") and not last:
                self.mode = "in_cell"
                return
            if nm == "tr":
                self.mode = "in_row"
                return
            if nm in ("tbody", "thead", "tfoot"):
                self.mode = "in_table_body"
                return
            if nm == "caption":
                self.mode = "in_caption"
                return
            if nm == "colgroup":
                self.mode = "in_colgroup"
                return
            if nm == "table":
                self.mode = "in_table"
                return
            if nm == "template":
                self.mode = self.template_modes[-1]
                return
            if nm == "head" and not last:
                self.mode = "in_head"
                return
            if nm == "body":
                self.mode = "in_body"
                return
            if nm == "frameset":
                self.mode = "in_frameset"
                return
            if nm == "html":
                self.mode = "before_head" if self.head_elem is None else "after_head"
                return
        self.mode = "in_body"

    def _enter_raw(self, tag: TagTok, raw_state: str, push_el: bool = True) -> None:
        if push_el:
            self._insert_html_el(tag, push=True)
        self.orig_mode = self.mode
        self.mode = "text"
        self.tok_state = raw_state

    def _is_foreign_token(self, tok_kind: str, tok_val: object) -> bool:
        if tok_kind == "eof" or not self.open_elems:
            return False
        cur = self.open_elems[-1]
        if cur.ns == "html":
            return False
        if cur.ns == "mathml" and cur.name in MATHML_TEXT_INT:
            if tok_kind == "chars":
                return False
            if tok_kind == "tag":
                assert isinstance(tok_val, TagTok)
                if not tok_val.is_end and tok_val.name not in ("mglyph", "malignmark"):
                    return False
        if cur.ns == "mathml" and cur.name == "annotation-xml":
            if tok_kind == "tag" and isinstance(tok_val, TagTok) and not tok_val.is_end and tok_val.name == "svg":
                return False
            if self._is_mathml_ann_html_int(cur):
                if tok_kind == "chars" or (tok_kind == "tag" and isinstance(tok_val, TagTok) and not tok_val.is_end):
                    return False
        if cur.ns == "svg" and cur.name in SVG_HTML_INT:
            if tok_kind == "chars" or (tok_kind == "tag" and isinstance(tok_val, TagTok) and not tok_val.is_end):
                return False
        return True

    def _step_foreign(self, tok_kind: str, tok_val: object) -> None:
        if tok_kind == "chars":
            s = str(tok_val)
            if any(c not in ("\t", "\n", "\f", "\r", " ") for c in s):
                self.frameset_ok = False
            self._append_text(s)
            return
        if tok_kind == "comment":
            self._append_comment(str(tok_val))
            return
        assert tok_kind == "tag" and isinstance(tok_val, TagTok)
        tag = tok_val
        if not tag.is_end:
            font_break = tag.name == "font" and any(k in ("color", "face", "size") for k, _ in tag.attrs)
            if tag.name in FOREIGN_BREAKOUT_TAGS or font_break:
                while self.open_elems:
                    top = self.open_elems[-1]
                    if top.ns == "html" or (top.ns == "mathml" and top.name in MATHML_TEXT_INT) or (top.ns == "svg" and top.name in SVG_HTML_INT) or self._is_mathml_ann_html_int(top):
                        break
                    self.open_elems.pop()
                self._dispatch_mode(self.mode, tok_kind, tag)
                return
            cur_ns = self.open_elems[-1].ns
            adj_name = "foreignObject" if (cur_ns == "svg" and tag.name == "foreignobject") else tag.name
            ftag = TagTok(is_end=False, name=adj_name, self_closing=tag.self_closing, attrs=tag.attrs)
            self._insert_html_el(ftag, push=not tag.self_closing, ns=cur_ns)
            return
        if tag.name in ("br", "p"):
            while self.open_elems:
                top = self.open_elems[-1]
                if top.ns == "html" or (top.ns == "mathml" and top.name in MATHML_TEXT_INT) or (top.ns == "svg" and top.name in SVG_HTML_INT) or self._is_mathml_ann_html_int(top):
                    break
                self.open_elems.pop()
            self._dispatch_mode(self.mode, tok_kind, tag)
            return
        last_html = self.open_elems.html_ns_pos[-1] if self.open_elems.html_ns_pos else -1
        stop_idx = last_html if last_html > 0 else 0
        match_pos = self.open_elems.last_any_lower_pos(tag.name)
        if match_pos > stop_idx:
            del self.open_elems[match_pos:]
            return
        if last_html > 0:
            self._dispatch_mode(self.mode, tok_kind, tag)
        return

    def _foster_in_body(self, tok_kind: str, tok_val: object) -> None:
        prev = self.foster_parenting
        self._dispatch_stack.append(("set_foster", prev, None, None))
        self.foster_parenting = True
        self._dispatch_mode("in_body", tok_kind, tok_val)

    def _close_cell(self) -> None:
        self._gen_implied()
        self._pop_until_html({"td", "th"})
        self._clear_fmt_to_marker()
        self.mode = "in_row"

    def _dispatch_mode(self, mode: str, tok_kind: str, tok_val: object) -> None:
        self._dispatch_stack.append(("step", mode, tok_kind, tok_val))

    def _run_dispatch_loop(self) -> None:
        while self._dispatch_stack:
            op, arg1, arg2, arg3 = self._dispatch_stack.pop()
            if op == "set_foster":
                self.foster_parenting = bool(arg1)
            elif op == "remove_head":
                if isinstance(arg1, DomNode) and arg1 in self.open_elems:
                    self.open_elems.remove(arg1)
            elif op == "set_mode":
                self.mode = str(arg1)
            else:
                self._step_mode(str(arg1), str(arg2), arg3)

    def process_token(self, tok_kind: str, tok_val: object) -> None:
        if self.ignore_lf:
            self.ignore_lf = False
            if tok_kind == "chars":
                s = str(tok_val)
                if s.startswith("\n"):
                    s = s[1:]
                if not s:
                    return
                tok_val = s

        if tok_kind == "doctype":
            if self.mode == "initial":
                dt_name, pub_id, sys_id, fq = tok_val  # type: ignore[misc]
                if is_quirky_doctype(dt_name, pub_id, sys_id, fq):
                    self.quirks = True
                self._append_child(self.doc, self._make_node("doctype"))
                self.mode = "before_html"
            return

        if self._is_foreign_token(tok_kind, tok_val):
            self._step_foreign(tok_kind, tok_val)
            self._run_dispatch_loop()
            return

        self._dispatch_mode(self.mode, tok_kind, tok_val)
        self._run_dispatch_loop()

    def _split_leading_ws(self, s: str) -> tuple[str, str]:
        i = 0
        while i < len(s) and s[i] in ("\t", "\n", "\f", "\r", " "):
            i += 1
        return s[:i], s[i:]

    def _step_mode(self, mode: str, tok_kind: str, tok_val: object) -> None:
        if mode == "in_table_text":
            if tok_kind == "chars":
                self.pending_table_text.append(str(tok_val))
                return
            joined = "".join(self.pending_table_text)
            self.pending_table_text.clear()
            orig = self.orig_mode or "in_table"
            self.orig_mode = None
            self.mode = orig
            self._dispatch_mode(orig, tok_kind, tok_val)
            if any(c not in ("\t", "\n", "\f", "\r", " ") for c in joined):
                self._foster_in_body("chars", joined)
            else:
                self._append_text(joined)
            return

        if mode == "initial":
            if tok_kind == "chars":
                _, rest = self._split_leading_ws(str(tok_val))
                if not rest:
                    return
                tok_val = rest
            elif tok_kind == "comment":
                self._append_comment(str(tok_val), parent=self.doc)
                return
            self.quirks = True
            self.mode = "before_html"
            self._dispatch_mode("before_html", tok_kind, tok_val)
            return

        if mode == "before_html":
            if tok_kind == "comment":
                self._append_comment(str(tok_val), parent=self.doc)
                return
            if tok_kind == "chars":
                _, rest = self._split_leading_ws(str(tok_val))
                if not rest:
                    return
                tok_val = rest
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                if not tok_val.is_end and tok_val.name == "html":
                    root = self._make_node("el", name="html", ns="html", attrs=tok_val.attrs)
                    self._append_child(self.doc, root)
                    self.open_elems.append(root)
                    self.mode = "before_head"
                    return
                if tok_val.is_end and tok_val.name not in ("head", "body", "html", "br"):
                    return
            root = self._make_node("el", name="html", ns="html")
            self._append_child(self.doc, root)
            self.open_elems.append(root)
            self.mode = "before_head"
            self._dispatch_mode("before_head", tok_kind, tok_val)
            return

        if mode == "before_head":
            if tok_kind == "chars":
                _, rest = self._split_leading_ws(str(tok_val))
                if not rest:
                    return
                tok_val = rest
            elif tok_kind == "comment":
                self._append_comment(str(tok_val))
                return
            elif tok_kind == "tag" and isinstance(tok_val, TagTok):
                if not tok_val.is_end and tok_val.name == "html":
                    self._dispatch_mode("in_body", tok_kind, tok_val)
                    return
                if not tok_val.is_end and tok_val.name == "head":
                    self.head_elem = self._insert_html_el(tok_val, push=True)
                    self.mode = "in_head"
                    return
                if tok_val.is_end and tok_val.name not in ("head", "body", "html", "br"):
                    return
            self.head_elem = self._insert_html_el(TagTok(False, "head"), push=True)
            self.mode = "in_head"
            self._dispatch_mode("in_head", tok_kind, tok_val)
            return

        if mode == "in_head":
            if tok_kind == "chars":
                ws, rest = self._split_leading_ws(str(tok_val))
                if ws:
                    self._append_text(ws)
                if not rest:
                    return
                tok_val = rest
            elif tok_kind == "comment":
                self._append_comment(str(tok_val))
                return
            elif tok_kind == "tag" and isinstance(tok_val, TagTok):
                t = tok_val
                if not t.is_end:
                    if t.name == "html":
                        self._dispatch_mode("in_body", tok_kind, t)
                        return
                    if t.name in ("base", "basefont", "bgsound", "link", "meta"):
                        self._insert_html_el(t, push=False)
                        return
                    if t.name == "title":
                        self._enter_raw(t, "RCDATA")
                        return
                    if t.name in ("noframes", "style", "noscript"):
                        self._enter_raw(t, "RAWTEXT")
                        return
                    if t.name == "script":
                        self._enter_raw(t, "SCRIPT_DATA")
                        return
                    if t.name == "template":
                        self._insert_html_el(t, push=True)
                        self._push_fmt_marker()
                        self.frameset_ok = False
                        self.mode = "in_template"
                        self.template_modes.append("in_template")
                        return
                    if t.name == "head":
                        return
                else:
                    if t.name == "head":
                        self.open_elems.pop()
                        self.mode = "after_head"
                        return
                    if t.name == "template":
                        if self._in_open_html("template"):
                            self._gen_implied(thorough=True)
                            self._pop_until_html({"template"})
                            self._clear_fmt_to_marker()
                            self.template_modes.pop()
                            self._reset_insertion_mode()
                        return
                    if t.name not in ("body", "html", "br"):
                        return
            self.open_elems.pop()
            self.mode = "after_head"
            self._dispatch_mode("after_head", tok_kind, tok_val)
            return

        if mode == "after_head":
            if tok_kind == "chars":
                ws, rest = self._split_leading_ws(str(tok_val))
                if ws:
                    self._append_text(ws)
                if not rest:
                    return
                tok_val = rest
            elif tok_kind == "comment":
                self._append_comment(str(tok_val))
                return
            elif tok_kind == "tag" and isinstance(tok_val, TagTok):
                t = tok_val
                if not t.is_end:
                    if t.name == "html":
                        self._dispatch_mode("in_body", tok_kind, t)
                        return
                    if t.name == "body":
                        self._insert_html_el(t, push=True)
                        self.frameset_ok = False
                        self.mode = "in_body"
                        return
                    if t.name == "frameset":
                        self._insert_html_el(t, push=True)
                        self.mode = "in_frameset"
                        return
                    if t.name in ("base", "basefont", "bgsound", "link", "meta", "noframes", "script", "style", "template", "title"):
                        assert self.head_elem is not None
                        self._dispatch_stack.append(("remove_head", self.head_elem, None, None))
                        self.open_elems.append(self.head_elem)
                        self._dispatch_mode("in_head", tok_kind, t)
                        return
                    if t.name == "head":
                        return
                else:
                    if t.name == "template":
                        self._dispatch_mode("in_head", tok_kind, t)
                        return
                    if t.name not in ("body", "html", "br"):
                        return
            self._insert_html_el(TagTok(False, "body"), push=True)
            self.mode = "in_body"
            self._dispatch_mode("in_body", tok_kind, tok_val)
            return

        if mode == "text":
            if tok_kind == "chars":
                self._append_text(str(tok_val))
                return
            if tok_kind == "eof":
                self.open_elems.pop()
                orig = self.orig_mode or "in_body"
                self.orig_mode = None
                self.mode = orig
                self._dispatch_mode(orig, tok_kind, tok_val)
                return
            if tok_kind == "tag":
                self.open_elems.pop()
                orig = self.orig_mode or "in_body"
                self.orig_mode = None
                self.mode = orig
                return
            return

        if mode == "in_body":
            if tok_kind == "chars":
                s = str(tok_val)
                self._reconstruct_fmt()
                if any(c not in ("\t", "\n", "\f", "\r", " ") for c in s):
                    self.frameset_ok = False
                self._append_text(s)
                return
            if tok_kind == "comment":
                self._append_comment(str(tok_val))
                return
            if tok_kind == "eof":
                if self.template_modes:
                    self._dispatch_mode("in_template", tok_kind, tok_val)
                return
            assert tok_kind == "tag" and isinstance(tok_val, TagTok)
            t = tok_val
            if not t.is_end:
                nm = t.name
                if nm == "html":
                    return
                if nm in ("base", "basefont", "bgsound", "link", "meta", "noframes", "script", "style", "template", "title"):
                    self._dispatch_mode("in_head", tok_kind, t)
                    return
                if nm == "body":
                    if len(self.open_elems) > 1 and self.open_elems[1].ns == "html" and self.open_elems[1].name == "body" and not self._in_open_html("template"):
                        self.frameset_ok = False
                    return
                if nm == "frameset":
                    if not self.frameset_ok:
                        return
                    if len(self.open_elems) <= 1 or not (self.open_elems[1].ns == "html" and self.open_elems[1].name == "body"):
                        return
                    body_node = self.open_elems[1]
                    if body_node.parent is not None:
                        body_node.parent.children = [c for c in body_node.parent.children if c is not body_node]
                        body_node.parent = None
                    self._discarding_body = True
                    try:
                        del self.open_elems[1:]
                    finally:
                        self._discarding_body = False
                    self._body_doomed_if_kept = False
                    self._insert_html_el(t, push=True)
                    self.mode = "in_frameset"
                    return
                if nm in P_CLOSING_BLOCKS:
                    self._close_p_in_button_scope()
                    self._insert_html_el(t, push=True)
                    return
                if nm in HEADING_ELEMENTS:
                    self._close_p_in_button_scope()
                    if self.open_elems and self.open_elems[-1].ns == "html" and self.open_elems[-1].name in HEADING_ELEMENTS:
                        self.open_elems.pop()
                    self._insert_html_el(t, push=True)
                    return
                if nm in ("pre", "listing"):
                    self._close_p_in_button_scope()
                    self._insert_html_el(t, push=True)
                    self.ignore_lf = True
                    self.frameset_ok = False
                    return
                if nm == "form":
                    if self.form_elem is not None and not self._in_open_html("template"):
                        return
                    self._close_p_in_button_scope()
                    el = self._insert_html_el(t, push=True)
                    if not self._in_open_html("template"):
                        self.form_elem = el
                    return
                if nm in ("li", "dd", "dt"):
                    self.frameset_ok = False
                    if nm == "li":
                        cand_pos = self.open_elems.last_html_pos("li")
                    else:
                        cand_pos = max(self.open_elems.last_html_pos("dd"), self.open_elems.last_html_pos("dt"))
                    eb_pos = self.open_elems.extra_special_pos[-1] if self.open_elems.extra_special_pos else -1
                    if cand_pos >= 0 and cand_pos >= eb_pos:
                        close_nm = self.open_elems[cand_pos].name
                        self._gen_implied(except_html=close_nm)
                        self._pop_until_html({close_nm})
                    self._close_p_in_button_scope()
                    self._insert_html_el(t, push=True)
                    return
                if nm == "plaintext":
                    self._close_p_in_button_scope()
                    self._insert_html_el(t, push=True)
                    self.tok_state = "PLAINTEXT"
                    return
                if nm == "button":
                    if self._in_scope("button"):
                        self._gen_implied()
                        self._pop_until_html({"button"})
                    self._reconstruct_fmt()
                    self._insert_html_el(t, push=True)
                    self.frameset_ok = False
                    return
                if nm == "a":
                    a_ent = self._fmt_tag_tails[-1].get("a")
                    if a_ent is not None and a_ent.el is not None:
                        a_el = a_ent.el
                        self._adoption_agency("a")
                        rem_ent = self._find_top_fmt_entry(a_el.nid)
                        if rem_ent is not None:
                            self._fmt_remove_top_entry(rem_ent)
                        if a_el in self.open_elems:
                            self.open_elems.remove(a_el)
                    self._reconstruct_fmt()
                    el = self._insert_html_el(t, push=True)
                    self._push_fmt(el, t)
                    return
                if nm in FORMATTING_ELEMENTS:
                    self._reconstruct_fmt()
                    if nm == "nobr" and self._in_scope("nobr"):
                        self._adoption_agency("nobr")
                        self._reconstruct_fmt()
                    el = self._insert_html_el(t, push=True)
                    self._push_fmt(el, t)
                    return
                if nm in ("applet", "marquee", "object"):
                    self._reconstruct_fmt()
                    self._insert_html_el(t, push=True)
                    self._push_fmt_marker()
                    self.frameset_ok = False
                    return
                if nm == "table":
                    if not self.quirks:
                        self._close_p_in_button_scope()
                    self._insert_html_el(t, push=True)
                    self.frameset_ok = False
                    self.mode = "in_table"
                    return
                if nm in ("area", "br", "embed", "img", "keygen", "wbr", "input"):
                    keep_fs = nm == "input" and ascii_lower(t.attr_dict().get("type", "")) == "hidden"
                    self._reconstruct_fmt()
                    self._insert_html_el(t, push=False)
                    if not keep_fs:
                        self.frameset_ok = False
                    return
                if nm in ("param", "source", "track"):
                    self._insert_html_el(t, push=False)
                    return
                if nm == "hr":
                    self._close_p_in_button_scope()
                    self._insert_html_el(t, push=False)
                    self.frameset_ok = False
                    return
                if nm == "image":
                    self._dispatch_mode("in_body", "tag", TagTok(False, "img", t.self_closing, t.attrs))
                    return
                if nm == "textarea":
                    self.ignore_lf = True
                    self.frameset_ok = False
                    self._enter_raw(t, "RCDATA")
                    return
                if nm == "xmp":
                    self._close_p_in_button_scope()
                    self._reconstruct_fmt()
                    self.frameset_ok = False
                    self._enter_raw(t, "RAWTEXT")
                    return
                if nm == "iframe":
                    self.frameset_ok = False
                    self._enter_raw(t, "RAWTEXT")
                    return
                if nm in ("noembed", "noscript"):
                    self._enter_raw(t, "RAWTEXT")
                    return
                if nm == "select":
                    self._reconstruct_fmt()
                    self._insert_html_el(t, push=True)
                    self.frameset_ok = False
                    if self.mode in ("in_table", "in_caption", "in_table_body", "in_row", "in_cell"):
                        self.mode = "in_select_in_table"
                    else:
                        self.mode = "in_select"
                    return
                if nm in ("optgroup", "option"):
                    if self._cur_is_html("option"):
                        self.open_elems.pop()
                    self._reconstruct_fmt()
                    self._insert_html_el(t, push=True)
                    return
                if nm in ("rb", "rtc"):
                    if self._in_scope("ruby"):
                        self._gen_implied()
                    self._insert_html_el(t, push=True)
                    return
                if nm in ("rp", "rt"):
                    if self._in_scope("ruby"):
                        self._gen_implied(except_html="rtc")
                    self._insert_html_el(t, push=True)
                    return
                if nm == "math":
                    self._reconstruct_fmt()
                    self._insert_html_el(t, push=not t.self_closing, ns="mathml")
                    return
                if nm == "svg":
                    self._reconstruct_fmt()
                    self._insert_html_el(t, push=not t.self_closing, ns="svg")
                    return
                if nm in ("caption", "col", "colgroup", "frame", "head", "tbody", "td", "tfoot", "th", "thead", "tr"):
                    return
                self._reconstruct_fmt()
                self._insert_html_el(t, push=True)
                return

            # End tags in `in_body`
            nm = t.name
            if nm == "template":
                self._dispatch_mode("in_head", tok_kind, t)
                return
            if nm == "body":
                if self._in_scope("body"):
                    self.mode = "after_body"
                return
            if nm == "html":
                if self._in_scope("body"):
                    self.mode = "after_body"
                    self._dispatch_mode("after_body", tok_kind, t)
                return
            if nm in GENERIC_END_BLOCKS:
                if self._in_scope(nm):
                    self._gen_implied()
                    self._pop_until_html({nm})
                return
            if nm == "form":
                if not self._in_open_html("template"):
                    node = self.form_elem
                    self.form_elem = None
                    if node is None or not self._in_scope_node(node):
                        return
                    self._gen_implied()
                    if node in self.open_elems:
                        self.open_elems.remove(node)
                else:
                    if not self._in_scope("form"):
                        return
                    self._gen_implied()
                    self._pop_until_html({"form"})
                return
            if nm == "p":
                if not self._in_scope("p", "button"):
                    self._insert_html_el(TagTok(False, "p"), push=True)
                self._close_p_in_button_scope()
                return
            if nm in ("li", "dd", "dt"):
                sc = "list" if nm == "li" else "default"
                if self._in_scope(nm, sc):
                    self._gen_implied(except_html=nm)
                    self._pop_until_html({nm})
                return
            if nm in HEADING_ELEMENTS:
                if self._any_heading_in_scope():
                    self._gen_implied()
                    self._pop_until_html(HEADING_ELEMENTS)
                return
            if nm in FORMATTING_ELEMENTS:
                self._adoption_agency(nm)
                return
            if nm in ("applet", "marquee", "object"):
                if self._in_scope(nm):
                    self._gen_implied()
                    self._pop_until_html({nm})
                    self._clear_fmt_to_marker()
                return
            if nm == "br":
                self._dispatch_mode("in_body", "tag", TagTok(False, "br"))
                return
            self._any_other_end_in_body(nm)
            return

        if mode == "in_table":
            if tok_kind == "chars":
                if self._cur().ns == "html" and self._cur().name in ("table", "tbody", "tfoot", "thead", "tr"):
                    self.pending_table_text.clear()
                    self.orig_mode = self.mode
                    self.mode = "in_table_text"
                    self._dispatch_mode("in_table_text", tok_kind, tok_val)
                else:
                    self._foster_in_body(tok_kind, tok_val)
                return
            if tok_kind == "comment":
                self._append_comment(str(tok_val))
                return
            if tok_kind == "eof":
                self._dispatch_mode("in_body", tok_kind, tok_val)
                return
            assert tok_kind == "tag" and isinstance(tok_val, TagTok)
            t = tok_val
            if not t.is_end:
                if t.name == "caption":
                    self._pop_until_current_html(TABLE_SCOPE)
                    self._push_fmt_marker()
                    self._insert_html_el(t, push=True)
                    self.mode = "in_caption"
                    return
                if t.name == "colgroup":
                    self._pop_until_current_html(TABLE_SCOPE)
                    self._insert_html_el(t, push=True)
                    self.mode = "in_colgroup"
                    return
                if t.name == "col":
                    self._pop_until_current_html(TABLE_SCOPE)
                    self._insert_html_el(TagTok(False, "colgroup"), push=True)
                    self.mode = "in_colgroup"
                    self._dispatch_mode("in_colgroup", tok_kind, t)
                    return
                if t.name in ("tbody", "tfoot", "thead"):
                    self._pop_until_current_html(TABLE_SCOPE)
                    self._insert_html_el(t, push=True)
                    self.mode = "in_table_body"
                    return
                if t.name in ("td", "th", "tr"):
                    self._pop_until_current_html(TABLE_SCOPE)
                    self._insert_html_el(TagTok(False, "tbody"), push=True)
                    self.mode = "in_table_body"
                    self._dispatch_mode("in_table_body", tok_kind, t)
                    return
                if t.name == "table":
                    if self._in_scope("table", "table"):
                        self._pop_until_html({"table"})
                        self._reset_insertion_mode()
                        self._dispatch_mode(self.mode, tok_kind, t)
                    return
                if t.name in ("style", "script", "template"):
                    self._dispatch_mode("in_head", tok_kind, t)
                    return
                if t.name == "input" and ascii_lower(t.attr_dict().get("type", "")) == "hidden":
                    self._insert_html_el(t, push=False)
                    return
                if t.name == "form":
                    if not self._in_open_html("template") and self.form_elem is None:
                        self.form_elem = self._insert_html_el(t, push=False)
                    return
            else:
                if t.name == "table":
                    if self._in_scope("table", "table"):
                        self._pop_until_html({"table"})
                        self._reset_insertion_mode()
                    return
                if t.name in ("body", "caption", "col", "colgroup", "html", "tbody", "td", "tfoot", "th", "thead", "tr"):
                    return
                if t.name == "template":
                    self._dispatch_mode("in_head", tok_kind, t)
                    return
            self._foster_in_body(tok_kind, t)
            return

        if mode == "in_caption":
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                t = tok_val
                if (not t.is_end and t.name in ("caption", "col", "colgroup", "tbody", "td", "tfoot", "th", "thead", "tr")) or (
                    t.is_end and t.name in ("table", "caption")
                ):
                    if self._in_scope("caption", "table"):
                        self._gen_implied()
                        self._pop_until_html({"caption"})
                        self._clear_fmt_to_marker()
                        self.mode = "in_table"
                        if not (t.is_end and t.name == "caption"):
                            self._dispatch_mode("in_table", tok_kind, t)
                    return
                if t.is_end and t.name in ("body", "col", "colgroup", "html", "tbody", "td", "tfoot", "th", "thead", "tr"):
                    return
            self._dispatch_mode("in_body", tok_kind, tok_val)
            return

        if mode == "in_colgroup":
            if tok_kind == "chars":
                ws, rest = self._split_leading_ws(str(tok_val))
                if ws:
                    self._append_text(ws)
                if not rest:
                    return
                tok_val = rest
            elif tok_kind == "comment":
                self._append_comment(str(tok_val))
                return
            elif tok_kind == "eof":
                self._dispatch_mode("in_body", tok_kind, tok_val)
                return
            elif tok_kind == "tag" and isinstance(tok_val, TagTok):
                t = tok_val
                if not t.is_end and t.name == "html":
                    self._dispatch_mode("in_body", tok_kind, t)
                    return
                if not t.is_end and t.name == "col":
                    self._insert_html_el(t, push=False)
                    return
                if t.is_end and t.name == "colgroup":
                    if self._cur_is_html("colgroup"):
                        self.open_elems.pop()
                        self.mode = "in_table"
                    return
                if t.is_end and t.name == "col":
                    return
                if t.name == "template":
                    self._dispatch_mode("in_head", tok_kind, t)
                    return
            if self._cur_is_html("colgroup"):
                self.open_elems.pop()
                self.mode = "in_table"
                self._dispatch_mode("in_table", tok_kind, tok_val)
            return

        if mode == "in_table_body":
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                t = tok_val
                ctx = {"tbody", "tfoot", "thead", "template", "html"}
                if not t.is_end and t.name == "tr":
                    self._pop_until_current_html(ctx)
                    self._insert_html_el(t, push=True)
                    self.mode = "in_row"
                    return
                if not t.is_end and t.name in ("th", "td"):
                    self._pop_until_current_html(ctx)
                    self._insert_html_el(TagTok(False, "tr"), push=True)
                    self.mode = "in_row"
                    self._dispatch_mode("in_row", tok_kind, t)
                    return
                if t.is_end and t.name in ("tbody", "tfoot", "thead"):
                    if self._in_scope(t.name, "table"):
                        self._pop_until_current_html(ctx)
                        self.open_elems.pop()
                        self.mode = "in_table"
                    return
                if (not t.is_end and t.name in ("caption", "col", "colgroup", "tbody", "tfoot", "thead")) or (t.is_end and t.name == "table"):
                    if any(self._in_scope(x, "table") for x in ("tbody", "thead", "tfoot")):
                        self._pop_until_current_html(ctx)
                        self.open_elems.pop()
                        self.mode = "in_table"
                        self._dispatch_mode("in_table", tok_kind, t)
                    return
                if t.is_end and t.name in ("body", "caption", "col", "colgroup", "html", "td", "th", "tr"):
                    return
            self._dispatch_mode("in_table", tok_kind, tok_val)
            return

        if mode == "in_row":
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                t = tok_val
                rctx = {"tr", "template", "html"}
                if not t.is_end and t.name in ("th", "td"):
                    self._pop_until_current_html(rctx)
                    self._insert_html_el(t, push=True)
                    self.mode = "in_cell"
                    self._push_fmt_marker()
                    return
                if t.is_end and t.name == "tr":
                    if self._in_scope("tr", "table"):
                        self._pop_until_current_html(rctx)
                        self.open_elems.pop()
                        self.mode = "in_table_body"
                    return
                if (not t.is_end and t.name in ("caption", "col", "colgroup", "tbody", "tfoot", "thead", "tr")) or (t.is_end and t.name == "table"):
                    if self._in_scope("tr", "table"):
                        self._pop_until_current_html(rctx)
                        self.open_elems.pop()
                        self.mode = "in_table_body"
                        self._dispatch_mode("in_table_body", tok_kind, t)
                    return
                if t.is_end and t.name in ("tbody", "tfoot", "thead"):
                    if self._in_scope(t.name, "table") and self._in_scope("tr", "table"):
                        self._pop_until_current_html(rctx)
                        self.open_elems.pop()
                        self.mode = "in_table_body"
                        self._dispatch_mode("in_table_body", tok_kind, t)
                    return
                if t.is_end and t.name in ("body", "caption", "col", "colgroup", "html", "td", "th"):
                    return
            self._dispatch_mode("in_table", tok_kind, tok_val)
            return

        if mode == "in_cell":
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                t = tok_val
                if t.is_end and t.name in ("td", "th"):
                    if self._in_scope(t.name, "table"):
                        self._gen_implied()
                        self._pop_until_html({t.name})
                        self._clear_fmt_to_marker()
                        self.mode = "in_row"
                    return
                if not t.is_end and t.name in ("caption", "col", "colgroup", "tbody", "td", "tfoot", "th", "thead", "tr"):
                    if self._in_scope("td", "table") or self._in_scope("th", "table"):
                        self._close_cell()
                        self._dispatch_mode("in_row", tok_kind, t)
                    return
                if t.is_end and t.name in ("body", "caption", "col", "colgroup", "html"):
                    return
                if t.is_end and t.name in ("table", "tbody", "tfoot", "thead", "tr"):
                    if self._in_scope(t.name, "table"):
                        self._close_cell()
                        self._dispatch_mode("in_row", tok_kind, t)
                    return
            self._dispatch_mode("in_body", tok_kind, tok_val)
            return

        if mode == "in_select_in_table":
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                t = tok_val
                if not t.is_end and t.name in ("caption", "table", "tbody", "tfoot", "thead", "tr", "td", "th"):
                    self._pop_until_html({"select"})
                    self._reset_insertion_mode()
                    self._dispatch_mode(self.mode, tok_kind, t)
                    return
                if t.is_end and t.name in ("caption", "table", "tbody", "tfoot", "thead", "tr", "td", "th"):
                    if self._in_scope(t.name, "table"):
                        self._pop_until_html({"select"})
                        self._reset_insertion_mode()
                        self._dispatch_mode(self.mode, tok_kind, t)
                    return
            self._dispatch_mode("in_select", tok_kind, tok_val)
            return

        if mode == "in_select":
            if tok_kind == "chars":
                self._append_text(str(tok_val))
                return
            if tok_kind == "comment":
                self._append_comment(str(tok_val))
                return
            if tok_kind == "eof":
                self._dispatch_mode("in_body", tok_kind, tok_val)
                return
            assert tok_kind == "tag" and isinstance(tok_val, TagTok)
            t = tok_val
            if not t.is_end:
                if t.name == "html":
                    self._dispatch_mode("in_body", tok_kind, t)
                    return
                if t.name == "option":
                    if self._cur_is_html("option"):
                        self.open_elems.pop()
                    self._insert_html_el(t, push=True)
                    return
                if t.name == "optgroup":
                    if self._cur_is_html("option"):
                        self.open_elems.pop()
                    if self._cur_is_html("optgroup"):
                        self.open_elems.pop()
                    self._insert_html_el(t, push=True)
                    return
                if t.name == "hr":
                    if self._cur_is_html("option"):
                        self.open_elems.pop()
                    if self._cur_is_html("optgroup"):
                        self.open_elems.pop()
                    self._insert_html_el(t, push=False)
                    return
                if t.name == "select":
                    if self._in_scope("select", "select"):
                        self._pop_until_html({"select"})
                        self._reset_insertion_mode()
                    return
                if t.name in ("input", "keygen", "textarea"):
                    if self._in_scope("select", "select"):
                        self._pop_until_html({"select"})
                        self._reset_insertion_mode()
                        self._dispatch_mode(self.mode, tok_kind, t)
                    return
                if t.name in ("script", "template"):
                    self._dispatch_mode("in_head", tok_kind, t)
                    return
                return
            else:
                if t.name == "optgroup":
                    if len(self.open_elems) >= 2 and self._cur_is_html("option") and self.open_elems[-2].ns == "html" and self.open_elems[-2].name == "optgroup":
                        self.open_elems.pop()
                    if self._cur_is_html("optgroup"):
                        self.open_elems.pop()
                    return
                if t.name == "option":
                    if self._cur_is_html("option"):
                        self.open_elems.pop()
                    return
                if t.name == "select":
                    if self._in_scope("select", "select"):
                        self._pop_until_html({"select"})
                        self._reset_insertion_mode()
                    return
                if t.name == "template":
                    self._dispatch_mode("in_head", tok_kind, t)
                    return
                return

        if mode == "in_template":
            if tok_kind in ("chars", "comment"):
                self._dispatch_mode("in_body", tok_kind, tok_val)
                return
            if tok_kind == "eof":
                if not self._in_open_html("template"):
                    return
                self._pop_until_html({"template"})
                self._clear_fmt_to_marker()
                self.template_modes.pop()
                self._reset_insertion_mode()
                self._dispatch_mode(self.mode, tok_kind, tok_val)
                return
            assert tok_kind == "tag" and isinstance(tok_val, TagTok)
            t = tok_val
            if (not t.is_end and t.name in ("base", "basefont", "bgsound", "link", "meta", "noframes", "script", "style", "template", "title")) or (
                t.is_end and t.name == "template"
            ):
                self._dispatch_mode("in_head", tok_kind, t)
                return
            if not t.is_end:
                new_m = "in_body"
                if t.name in ("caption", "colgroup", "tbody", "tfoot", "thead"):
                    new_m = "in_table"
                elif t.name == "col":
                    new_m = "in_colgroup"
                elif t.name == "tr":
                    new_m = "in_table_body"
                elif t.name in ("td", "th"):
                    new_m = "in_row"
                self.template_modes[-1] = new_m
                self.mode = new_m
                self._dispatch_mode(new_m, tok_kind, t)
            return

        if mode == "after_body":
            if tok_kind == "chars":
                ws, rest = self._split_leading_ws(str(tok_val))
                if not rest:
                    if ws:
                        self._dispatch_mode("in_body", "chars", ws)
                    return
                self._dispatch_mode("in_body", "chars", rest)
                self._dispatch_stack.append(("set_mode", "in_body", None, None))
                if ws:
                    self._dispatch_mode("in_body", "chars", ws)
                return
            if tok_kind == "comment":
                self._append_comment(str(tok_val), parent=self.open_elems[0])
                return
            if tok_kind == "eof":
                return
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                if not tok_val.is_end and tok_val.name == "html":
                    self._dispatch_mode("in_body", tok_kind, tok_val)
                    return
                if tok_val.is_end and tok_val.name == "html":
                    self.mode = "after_after_body"
                    return
            self.mode = "in_body"
            self._dispatch_mode("in_body", tok_kind, tok_val)
            return

        if mode == "in_frameset":
            if tok_kind == "chars":
                ws = "".join(c for c in str(tok_val) if c in ("\t", "\n", "\f", "\r", " "))
                if ws:
                    self._append_text(ws)
                return
            if tok_kind == "comment":
                self._append_comment(str(tok_val))
                return
            if tok_kind == "eof":
                return
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                t = tok_val
                if not t.is_end and t.name == "html":
                    self._dispatch_mode("in_body", tok_kind, t)
                    return
                if not t.is_end and t.name == "frameset":
                    self._insert_html_el(t, push=True)
                    return
                if t.is_end and t.name == "frameset":
                    if len(self.open_elems) > 1:
                        self.open_elems.pop()
                        if not self._cur_is_html("frameset"):
                            self.mode = "after_frameset"
                    return
                if not t.is_end and t.name == "frame":
                    self._insert_html_el(t, push=False)
                    return
                if not t.is_end and t.name == "noframes":
                    self._dispatch_mode("in_head", tok_kind, t)
                    return
            return

        if mode == "after_frameset":
            if tok_kind == "chars":
                ws = "".join(c for c in str(tok_val) if c in ("\t", "\n", "\f", "\r", " "))
                if ws:
                    self._append_text(ws)
                return
            if tok_kind == "comment":
                self._append_comment(str(tok_val))
                return
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                if not tok_val.is_end and tok_val.name == "html":
                    self._dispatch_mode("in_body", tok_kind, tok_val)
                    return
                if tok_val.is_end and tok_val.name == "html":
                    self.mode = "after_after_frameset"
                    return
                if not tok_val.is_end and tok_val.name == "noframes":
                    self._dispatch_mode("in_head", tok_kind, t := tok_val)
                    return
            return

        if mode == "after_after_body":
            if tok_kind == "comment":
                self._append_comment(str(tok_val), parent=self.doc)
                return
            if tok_kind == "eof":
                return
            if tok_kind == "chars":
                ws, rest = self._split_leading_ws(str(tok_val))
                if not rest:
                    if ws:
                        self._dispatch_mode("in_body", "chars", ws)
                    return
                self._dispatch_mode("in_body", "chars", rest)
                self._dispatch_stack.append(("set_mode", "in_body", None, None))
                if ws:
                    self._dispatch_mode("in_body", "chars", ws)
                return
            if tok_kind == "tag" and isinstance(tok_val, TagTok) and not tok_val.is_end and tok_val.name == "html":
                self._dispatch_mode("in_body", tok_kind, tok_val)
                return
            self.mode = "in_body"
            self._dispatch_mode("in_body", tok_kind, tok_val)
            return

        if mode == "after_after_frameset":
            if tok_kind == "comment":
                self._append_comment(str(tok_val), parent=self.doc)
                return
            if tok_kind == "chars":
                ws = "".join(c for c in str(tok_val) if c in ("\t", "\n", "\f", "\r", " "))
                if ws:
                    self._dispatch_mode("in_body", "chars", ws)
                return
            if tok_kind == "tag" and isinstance(tok_val, TagTok):
                if not tok_val.is_end and tok_val.name == "html":
                    self._dispatch_mode("in_body", tok_kind, tok_val)
                elif not tok_val.is_end and tok_val.name == "noframes":
                    self._dispatch_mode("in_head", tok_kind, tok_val)
            return

    def parse(self, raw_html: str) -> DomNode:
        src = raw_html.replace("\x00", "\ufffd").replace("\r\n", "\n").replace("\r", "\n")
        n = len(src)
        pos = 0
        char_buf: list[str] = []

        def flush_chars() -> None:
            if char_buf:
                s = "".join(char_buf)
                char_buf.clear()
                self.process_token("chars", s)

        def emit_tag_tok(tok: TagTok) -> None:
            flush_chars()
            if not tok.is_end:
                self.last_start_tag = tok.name
            self.tok_state = "DATA"
            self.process_token("tag", tok)

        def try_raw_end_tag(lt_pos: int) -> tuple[TagTok | None, int, bool]:
            """At src[lt_pos] == '<' and src[lt_pos+1] == '/', check in O(len(last_start_tag)) if appropriate end tag follows.
            Returns (tag_or_None, new_pos, matched_appropriate_prefix)."""
            target = self.last_start_tag
            tlen = len(target)
            if tlen == 0 or lt_pos + 2 + tlen >= n:
                return None, lt_pos, False
            if src[lt_pos + 2 + tlen] not in ("\t", "\n", "\f", " ", "/", ">"):
                return None, lt_pos, False
            for k in range(tlen):
                if ascii_lower_ch(src[lt_pos + 2 + k]) != target[k]:
                    return None, lt_pos, False
            flush_chars()
            tok, next_p = parse_tag_tail(src, lt_pos + 2 + tlen, True, target)
            return tok, next_p, True

        while pos < n:
            st = self.tok_state
            if st == "PLAINTEXT":
                char_buf.append(src[pos:])
                pos = n
                break

            if st in ("RCDATA", "RAWTEXT"):
                ch = src[pos]
                if st == "RCDATA" and ch == "&":
                    dec, pos = consume_charref(src, pos, False)
                    char_buf.append(dec)
                    continue
                if ch == "<" and pos + 1 < n and src[pos + 1] == "/":
                    tok, next_p, matched = try_raw_end_tag(pos)
                    if matched:
                        pos = next_p
                        if tok is not None:
                            emit_tag_tok(tok)
                        continue
                char_buf.append(ch)
                pos += 1
                continue

            if st == "SCRIPT_DATA":
                # Sub-states inside script data: "normal", "escaped", "escaped_dash", "escaped_dash_dash",
                # "double_escaped", "double_escaped_dash", "double_escaped_dash_dash"
                sub = "normal"
                while pos < n and self.tok_state == "SCRIPT_DATA":
                    ch = src[pos]
                    if sub == "normal":
                        if ch == "<":
                            if pos + 1 < n and src[pos + 1] == "/":
                                tok, next_p, matched = try_raw_end_tag(pos)
                                if matched:
                                    pos = next_p
                                    if tok is not None:
                                        emit_tag_tok(tok)
                                    break
                            elif src.startswith("<!--", pos):
                                char_buf.append("<!--")
                                pos += 4
                                sub = "escaped_dash_dash"
                                continue
                        char_buf.append(ch)
                        pos += 1
                    elif sub in ("escaped", "escaped_dash", "escaped_dash_dash"):
                        if ch == "-":
                            char_buf.append("-")
                            pos += 1
                            sub = "escaped_dash" if sub == "escaped" else "escaped_dash_dash"
                        elif ch == ">" and sub == "escaped_dash_dash":
                            char_buf.append(">")
                            pos += 1
                            sub = "normal"
                        elif ch == "<":
                            if pos + 1 < n and src[pos + 1] == "/":
                                tok, next_p, matched = try_raw_end_tag(pos)
                                if matched:
                                    pos = next_p
                                    if tok is not None:
                                        emit_tag_tok(tok)
                                    break
                                char_buf.append("<")
                                pos += 1
                                sub = "escaped"
                            elif pos + 1 < n and is_ascii_alpha(src[pos + 1]):
                                char_buf.append("<")
                                pos += 1
                                tmp_low: list[str] = []
                                while pos < n and is_ascii_alpha(src[pos]):
                                    if len(tmp_low) < 7:
                                        tmp_low.append(ascii_lower_ch(src[pos]))
                                    char_buf.append(src[pos])
                                    pos += 1
                                if pos < n and src[pos] in ("\t", "\n", "\f", " ", "/", ">"):
                                    char_buf.append(src[pos])
                                    pos += 1
                                    sub = "double_escaped" if "".join(tmp_low) == "script" else "escaped"
                                else:
                                    sub = "escaped"
                            else:
                                char_buf.append("<")
                                pos += 1
                                sub = "escaped"
                        else:
                            char_buf.append(ch)
                            pos += 1
                            sub = "escaped"
                    else:
                        # double_escaped, double_escaped_dash, double_escaped_dash_dash
                        if ch == "-":
                            char_buf.append("-")
                            pos += 1
                            sub = "double_escaped_dash" if sub == "double_escaped" else "double_escaped_dash_dash"
                        elif ch == ">" and sub == "double_escaped_dash_dash":
                            char_buf.append(">")
                            pos += 1
                            sub = "normal"
                        elif ch == "<":
                            char_buf.append("<")
                            pos += 1
                            if pos < n and src[pos] == "/":
                                char_buf.append("/")
                                pos += 1
                                tmp_low = []
                                while pos < n and is_ascii_alpha(src[pos]):
                                    if len(tmp_low) < 7:
                                        tmp_low.append(ascii_lower_ch(src[pos]))
                                    char_buf.append(src[pos])
                                    pos += 1
                                if pos < n and src[pos] in ("\t", "\n", "\f", " ", "/", ">"):
                                    char_buf.append(src[pos])
                                    pos += 1
                                    sub = "escaped" if "".join(tmp_low) == "script" else "double_escaped"
                                else:
                                    sub = "double_escaped"
                            else:
                                sub = "double_escaped"
                        else:
                            char_buf.append(ch)
                            pos += 1
                            sub = "double_escaped"
                continue

            # DATA state
            ch = src[pos]
            if ch == "&":
                dec, pos = consume_charref(src, pos, False)
                char_buf.append(dec)
                continue
            if ch != "<":
                next_amp = src.find("&", pos)
                next_lt = src.find("<", pos)
                candidates = [x for x in (next_amp, next_lt) if x != -1]
                stop = min(candidates) if candidates else n
                char_buf.append(src[pos:stop])
                pos = stop
                continue

            # ch == '<' in DATA state
            if pos + 1 >= n:
                char_buf.append("<")
                pos += 1
                break
            nxt = src[pos + 1]
            if nxt == "!":
                if src.startswith("<!--", pos):
                    flush_chars()
                    ctext, pos = parse_comment(src, pos + 4)
                    self.process_token("comment", ctext)
                    continue
                if pos + 9 <= n and ascii_lower(src[pos + 2 : pos + 9]) == "doctype":
                    flush_chars()
                    dt_info, pos = parse_doctype(src, pos + 9)
                    self.process_token("doctype", dt_info)
                    continue
                if src.startswith("<![CDATA[", pos) and self.adjusted_not_html_ns():
                    end_cd = src.find("]]>", pos + 9)
                    if end_cd == -1:
                        char_buf.append(src[pos + 9 :])
                        pos = n
                    else:
                        char_buf.append(src[pos + 9 : end_cd])
                        pos = end_cd + 3
                    continue
                flush_chars()
                end_b = src.find(">", pos + 2)
                if end_b == -1:
                    self.process_token("comment", src[pos + 2 :])
                    pos = n
                else:
                    self.process_token("comment", src[pos + 2 : end_b])
                    pos = end_b + 1
                continue

            if nxt == "?":
                flush_chars()
                end_b = src.find(">", pos + 1)
                if end_b == -1:
                    self.process_token("comment", src[pos + 1 :])
                    pos = n
                else:
                    self.process_token("comment", src[pos + 1 : end_b])
                    pos = end_b + 1
                continue

            if nxt == "/":
                if pos + 2 >= n:
                    char_buf.append("</")
                    pos = n
                    break
                c2 = src[pos + 2]
                if c2 == ">":
                    pos += 3
                    continue
                if is_ascii_alpha(c2):
                    j = pos + 2
                    tchars: list[str] = []
                    while j < n and src[j] not in ("\t", "\n", "\f", " ", "/", ">"):
                        tchars.append(ascii_lower_ch(src[j]))
                        j += 1
                    if j >= n:
                        pos = n
                        break
                    tok, pos = parse_tag_tail(src, j, True, "".join(tchars))
                    if tok is not None:
                        emit_tag_tok(tok)
                    continue
                flush_chars()
                end_b = src.find(">", pos + 2)
                if end_b == -1:
                    self.process_token("comment", src[pos + 2 :])
                    pos = n
                else:
                    self.process_token("comment", src[pos + 2 : end_b])
                    pos = end_b + 1
                continue

            if is_ascii_alpha(nxt):
                j = pos + 1
                tchars = []
                while j < n and src[j] not in ("\t", "\n", "\f", " ", "/", ">"):
                    tchars.append(ascii_lower_ch(src[j]))
                    j += 1
                if j >= n:
                    pos = n
                    break
                tok, pos = parse_tag_tail(src, j, False, "".join(tchars))
                if tok is not None:
                    emit_tag_tok(tok)
                continue

            char_buf.append("<")
            pos += 1

        flush_chars()
        self.process_token("eof", None)
        return self.doc


HTML_CANDIDATE_BLOCK_KINDS = {
    "h1": "html:heading",
    "h2": "html:heading",
    "h3": "html:heading",
    "h4": "html:heading",
    "h5": "html:heading",
    "h6": "html:heading",
    "p": "html:paragraph",
    "li": "html:list_item",
    "pre": "html:code",
    "blockquote": "html:blockquote",
}
HTML_EXCLUDED_TAGS = frozenset({"script", "style", "noscript", "template"})


def check_html_dom_depth_1based(doc: DomNode, max_object_depth: int) -> int:
    """Enforce 1-based element nesting depth (`root <html> == depth 1`, `<template>` fragment transparent)
    across the entire finalized HTML5 DOM tree (including `<head>`, `<body>`, foster-parented subtrees,
    and excluded subtrees) prior to Phase-5 leaf traversal and admission (§1.4, §5.2)."""
    max_seen = 0
    depth_stack: list[tuple[DomNode, int]] = [(doc, 0)]
    while depth_stack:
        cur, parent_depth = depth_stack.pop()
        if cur.kind == "el":
            cur_depth = parent_depth + 1
            require(cur_depth <= max_object_depth, f"limit_exceeded: max_object_depth ({cur_depth} > {max_object_depth})")
            if cur_depth > max_seen:
                max_seen = cur_depth
            for ch in reversed(cur.children):
                depth_stack.append((ch, cur_depth))
        elif cur.kind in ("doc", "frag"):
            for ch in reversed(cur.children):
                depth_stack.append((ch, parent_depth))
    return max_seen


def extract_and_admit_html_v0(
    raw_html: str,
    *,
    max_object_depth: int = 64,
    max_blocks: int = 50_000,
    max_output_bytes: int = 52_428_800,
    overflow_policy: str = "refuse",
) -> tuple[list[tuple[str, str]], bool]:
    """Execute tree-constructed HTML extraction and Phase-5 finalized-DOM leaf admission (§1.4, §2.2, §5.2):
    1. Parse the bounded UTF-8 input to a finalized WHATWG HTML5 DOM tree.
    2. Enforce `max_object_depth` (`root <html> == depth 1`) across the entire finalized DOM tree BEFORE leaf admission.
    3. Walk `selected_root` in finalized DOM pre-order and admit non-empty candidate leaves atomically, stopping
       DOM leaf traversal immediately upon the first rejected leaf under `truncate_partial`."""
    doc = Html5DocumentParser(max_object_depth=max_object_depth).parse(raw_html)
    check_html_dom_depth_1based(doc, max_object_depth)

    def find_first_body(root: DomNode) -> DomNode | None:
        search_stack: list[DomNode] = [root]
        while search_stack:
            cur = search_stack.pop()
            if cur.kind == "el":
                if cur.name in HTML_EXCLUDED_TAGS:
                    continue
                if cur.name == "body":
                    return cur
            for ch in reversed(cur.children):
                search_stack.append(ch)
        return None

    selected_root = find_first_body(doc) or doc
    leaves: list[tuple[str, str]] = []
    emitted_bytes = 0
    truncated = False
    b_stack: list[list[object]] = []
    pre_depth = 0

    def admit_candidate(kind: str, cleaned: str) -> bool:
        nonlocal emitted_bytes, truncated
        sep_bytes = 0 if not leaves else 1
        cand_bytes = len(cleaned.encode("utf-8"))
        if len(leaves) + 1 > max_blocks:
            if overflow_policy == "refuse":
                raise ControlFailure("limit_exceeded: max_blocks")
            truncated = True
            return False
        if emitted_bytes + sep_bytes + cand_bytes > max_output_bytes:
            if overflow_policy == "refuse":
                raise ControlFailure("limit_exceeded: max_output_bytes")
            truncated = True
            return False
        leaves.append((kind, cleaned))
        emitted_bytes += sep_bytes + cand_bytes
        return True

    def flush_top() -> bool:
        if not b_stack:
            return True
        top = b_stack[-1]
        kind = str(top[1])
        buf = filter_hygiene(str(top[2]))
        top[2] = ""
        if kind == "html:code":
            cleaned = buf.lstrip("\n").rstrip(TRIM_WS)
            if cleaned.strip(TRIM_WS) != "":
                return admit_candidate(kind, cleaned)
        else:
            cleaned = buf.strip(TRIM_WS)
            if cleaned != "":
                return admit_candidate(kind, cleaned)
        return True

    walk_stack: list[tuple[str, object]] = [("enter", selected_root)]
    while walk_stack:
        action, payload = walk_stack.pop()
        if action == "exit_el":
            t = str(payload)
            if pre_depth > 0:
                if t == "pre":
                    pre_depth -= 1
                    if pre_depth == 0 and b_stack and b_stack[-1][0] == "pre":
                        if not flush_top():
                            break
                        b_stack.pop()
            elif t in HTML_CANDIDATE_BLOCK_KINDS and b_stack and b_stack[-1][0] == t:
                if not flush_top():
                    break
                b_stack.pop()
            continue

        node = payload
        assert isinstance(node, DomNode)
        if node.kind == "text":
            if b_stack:
                data = node.name
                top = b_stack[-1]
                cur = str(top[2])
                if top[1] == "html:code":
                    top[2] = cur + data
                else:
                    trimmed = data.strip(TRIM_WS)
                    if trimmed != "":
                        if cur != "" and not cur.endswith("\n") and not cur.endswith(" "):
                            cur += " "
                        top[2] = cur + trimmed
            continue

        if node.kind in ("doc", "frag"):
            for ch in reversed(node.children):
                walk_stack.append(("enter", ch))
            continue

        if node.kind != "el":
            continue

        t = node.name
        if t in HTML_EXCLUDED_TAGS:
            continue
        if t == "br":
            if b_stack:
                cur = str(b_stack[-1][2])
                if not cur.endswith("\n"):
                    b_stack[-1][2] = cur + "\n"
            continue

        pushed_block = False
        if t not in ("html", "head", "body"):
            if pre_depth > 0:
                if t == "pre":
                    pre_depth += 1
                    pushed_block = True
            elif t in HTML_CANDIDATE_BLOCK_KINDS:
                if b_stack:
                    if not flush_top():
                        break
                b_stack.append([t, HTML_CANDIDATE_BLOCK_KINDS[t], ""])
                if t == "pre":
                    pre_depth = 1
                pushed_block = True

        if pushed_block:
            walk_stack.append(("exit_el", t))
        for ch in reversed(node.children):
            walk_stack.append(("enter", ch))

    return leaves, truncated


def extract_html_leaves_v0(raw_html: str) -> list[tuple[str, str]]:
    leaves, _ = extract_and_admit_html_v0(raw_html)
    return leaves


def simulate_pdf_pages_and_admission(
    page_streams: list[list[tuple[str, int, str]]],
    *,
    max_pages: int,
    max_blocks: int,
    max_output_bytes: int,
    overflow_policy: str,
) -> tuple[str, list[dict[str, int]], list[str], int]:
    """Page-granular PDF execution + leaf-granular admission simulator.
    Each page is a list of operators: ('text', baseline_y_mpt, scalars), ('image', 0, ''), or ('malformed', 0, '').
    Returns (doc_text, pages_summary, reasons, pages_executed)."""
    emitted_leaves: list[str] = []
    emitted_blocks = 0
    emitted_bytes = 0
    pages_summary: list[dict[str, int]] = []
    reasons: set[str] = set()
    pages_executed = 0

    for page_idx, ops in enumerate(page_streams, start=1):
        # Page-cap check happens BEFORE opening/decompressing/executing page_idx OR inspecting page-local object/XObject graphs!
        if page_idx > max_pages:
            if overflow_policy == "refuse":
                raise ControlFailure("limit_exceeded: max_pages")
            reasons.add("limit_truncated")
            break

        # Page-local object/XObject graph check & stream execution run only for pages <= max_pages!
        pages_executed += 1
        glyph_lines: list[tuple[int, int, str]] = []
        image_count = 0
        for seq, (op_kind, y_mpt, payload) in enumerate(ops):
            require(op_kind != "xobject_cycle", f"malformed: cyclic_object_graph on page {page_idx}")
            require(op_kind != "xobject_depth", f"limit_exceeded: max_xobject_depth on page {page_idx}")
            require(op_kind != "malformed", f"malformed: invalid_pdf_object on page {page_idx}")
            if op_kind == "image":
                image_count += 1
            elif op_kind == "text":
                cleaned = filter_hygiene(payload).strip(" \t")
                if cleaned:
                    glyph_lines.append((y_mpt, seq, cleaned))

        # Full-page line sort by top-down baseline_y_mpt, then creation order
        glyph_lines.sort(key=lambda g: (g[0], g[1]))
        candidate_lines = [g[2] for g in glyph_lines]

        if not candidate_lines:
            if image_count > 0:
                reasons.add("image_only_pages")
            pages_summary.append(
                {"page": page_idx, "line_count": 0, "utf8_bytes": 0, "scalar_count": 0, "image_count": image_count}
            )
            continue

        admitted_on_page: list[str] = []
        truncated_on_page = False
        for line_text in candidate_lines:
            l_bytes = len(line_text.encode("utf-8"))
            sep_bytes = 0 if not emitted_leaves else 1
            new_container = 1 if not admitted_on_page else 0
            blocks_needed = new_container + 1
            bytes_needed = sep_bytes + l_bytes
            if emitted_blocks + blocks_needed > max_blocks:
                if overflow_policy == "refuse":
                    raise ControlFailure("limit_exceeded: max_blocks")
                reasons.add("limit_truncated")
                truncated_on_page = True
                break
            if emitted_bytes + bytes_needed > max_output_bytes:
                if overflow_policy == "refuse":
                    raise ControlFailure("limit_exceeded: max_output_bytes")
                reasons.add("limit_truncated")
                truncated_on_page = True
                break
            admitted_on_page.append(line_text)
            emitted_leaves.append(line_text)
            emitted_blocks += blocks_needed
            emitted_bytes += bytes_needed

        pages_summary.append(
            {
                "page": page_idx,
                "line_count": len(admitted_on_page),
                "utf8_bytes": sum(len(s.encode("utf-8")) for s in admitted_on_page),
                "scalar_count": sum(len(s) for s in admitted_on_page),
                "image_count": image_count,
            }
        )
        if truncated_on_page:
            # Stop immediately after page_idx cutoff: subsequent pages k+1..N_total are never executed!
            break

    return "\n".join(emitted_leaves), pages_summary, sorted(reasons), pages_executed


def simulate_streaming_nonpaginated_admission(
    leaf_events: list[str],
    *,
    max_blocks: int,
    max_output_bytes: int,
    overflow_policy: str,
) -> tuple[str, int, list[str], int]:
    """Streaming non-paginated leaf admission (xml/docx/xlsx): stops token/part parsing immediately at rejected leaf."""
    emitted_leaves: list[str] = []
    emitted_bytes = 0
    reasons: list[str] = []
    inspected = 0
    for event in leaf_events:
        inspected += 1
        require(event != "__MALFORMED_TRAILING_XML__", "malformed: invalid_xml")
        l_bytes = len(event.encode("utf-8"))
        sep_bytes = 0 if not emitted_leaves else 1
        if len(emitted_leaves) + 1 > max_blocks:
            if overflow_policy == "refuse":
                raise ControlFailure("limit_exceeded: max_blocks")
            reasons.append("limit_truncated")
            break
        if emitted_bytes + sep_bytes + l_bytes > max_output_bytes:
            if overflow_policy == "refuse":
                raise ControlFailure("limit_exceeded: max_output_bytes")
            reasons.append("limit_truncated")
            break
        emitted_leaves.append(event)
        emitted_bytes += sep_bytes + l_bytes
    return "\n".join(emitted_leaves), len(emitted_leaves), sorted(set(reasons)), inspected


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

    # 4. Fractional font metric, rotated/scaled Type3 FontMatrix glyph advance, nonzero fe/ff translation, vs text-space TJ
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
    # Type3 nonzero translation FontMatrix=[0.001, 0, 0, 0.001, 0.01, 0] -> M_font_norm=[1_000_000, 0, 0, 1_000_000, 10_000, 0]
    # At Tfs=12pt, glyph origin (0, 0) maps to 0.12pt = 120_000 upt (120 mpt), NOT 120pt!
    m_font_trans = (1_000_000, 0, 0, 1_000_000, 10_000, 0)
    m_text_12 = (12_000_000, 0, 0, 12_000_000, 0, 0)
    ident_m = (1_000_000, 0, 0, 1_000_000, 0, 0)
    trm_trans = mat_mul(mat_mul(mat_mul(m_font_trans, m_text_12), ident_m), ident_m)
    gx0_upt, gy0_upt = transform_pt(0, 0, trm_trans)
    require(
        (gx0_upt, gy0_upt, round_div(gx0_upt, 1000)) == (120_000, 0, 120),
        f"Type3 FontMatrix fe/ff translation must preserve 1-unit text space (expected 120_000 upt, got {gx0_upt})",
    )

    # 5. /UserUnit scaling vector (612 x 792 with /UserUnit 2 -> 1224pt x 1584pt; max 75000.0 = 75_000_000_000)
    scaled_box, ctm_u2 = apply_user_unit((0, 0, 612_000_000, 792_000_000), 2_000_000)
    ux_u2, uy_u2 = transform_pt(72_000_000, 720_000_000, ctm_u2)
    px_u2, py_u2, w_u2, h_u2 = map_user_to_page_upt(ux_u2, uy_u2, scaled_box, 0)
    require(
        (round_div(px_u2, 1000), round_div(py_u2, 1000), round_div(w_u2, 1000), round_div(h_u2, 1000))
        == (144_000, 144_000, 1_224_000, 1_584_000),
        "non-default /UserUnit=2 scaling vector failed",
    )
    max_box, _ = apply_user_unit((0, 0, 1_000_000, 1_000_000), 75_000_000_000)
    require(max_box[2] == 75_000_000_000, "/UserUnit=75000.0 exact upper boundary must pass")
    assert_semantic_failure(lambda: apply_user_unit((0, 0, 612_000_000, 792_000_000), 0), "/UserUnit 0 rejected")
    assert_semantic_failure(
        lambda: apply_user_unit((0, 0, 612_000_000, 792_000_000), 75_000_000_001), "/UserUnit > 75000.0 rejected"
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

    # 8. Universal <= 32 scalar-per-glyph expansion bound + compact non-expanded CMap and CID /W interval tables
    check_glyph_expansion_bound("a" * 32, component_count=32, is_cmap=False)
    assert_semantic_failure(
        lambda: check_glyph_expansion_bound("a" * 33, component_count=1, is_cmap=True),
        "CMap > 32 scalars rejected",
    )
    assert_semantic_failure(
        lambda: check_glyph_expansion_bound("a" * 33, component_count=33, is_cmap=False),
        "simple-font glyph name > 32 components/scalars rejected",
    )
    cmap_tbl = CompactCMapTable()
    cmap_tbl.add_bfrange_string("00000000", "7FFFFFFF", "\u0000")
    require(cmap_tbl.interval_count(4) == 1, "bfrange must store 1 compact interval without per-code expansion")
    require(cmap_tbl.lookup(4, 0x0041) == "A", "compact bfrange lookup failed")
    cmap_tbl.add_bfrange_string("00000041", "00000041", "Z")
    require(cmap_tbl.lookup(4, 0x0041) == "Z" and cmap_tbl.lookup(4, 0x0042) == "B", "bfrange overlap precedence failed")
    assert_semantic_failure(
        lambda: cmap_tbl.lookup(4, 0xD800),
        "bfrange landing on UTF-16 surrogate scalar rejected at lookup",
    )
    assert_semantic_failure(
        lambda: cmap_tbl.add_bfrange_string("0050", "0040", "A"),
        "inverted bfrange srcLo > srcHi rejected",
    )
    assert_semantic_failure(
        lambda: cmap_tbl.add_bfrange_string("0000000000", "0000000001", "A"),
        ">4-byte CMap hex code rejected",
    )
    # O(R log R) construction & O(log R) lookup operation-count bounds across 4096 disjoint + overlapping ranges
    perf_cmap = CompactCMapTable()
    for r_i in range(4096):
        lo_code = r_i * 4
        hi_code = lo_code + 2
        perf_cmap.add_bfrange_string(f"{lo_code:04X}", f"{hi_code:04X}", "A")
    perf_cmap.compile()
    require(
        perf_cmap.build_steps <= 4096 * 12,
        f"CMap sweep-line build exceeded O(R log R) step budget: {perf_cmap.build_steps}",
    )
    for q_i in range(0, 16384, 17):
        _ = perf_cmap.lookup(2, q_i)
        require(
            perf_cmap.last_lookup_steps <= 15,
            f"CMap lookup exceeded O(log R) comparisons ({perf_cmap.last_lookup_steps} > 15)",
        )
    overflow_cmap = CompactCMapTable()
    for r_i in range(65_536):
        overflow_cmap.add_bfrange_string(f"{r_i:04X}", f"{r_i:04X}", "A")
    assert_semantic_failure(
        lambda: overflow_cmap.add_bfrange_string("0000", "0000", "B"),
        "CMap > 65536 records rejected before compilation",
    )

    cid_w_tbl = CompactCIDWidthTable()
    cid_w_tbl.add_range(0, 65_535, 600 * SCALE)
    require(len(cid_w_tbl.intervals) == 1 and cid_w_tbl.lookup(12_345) == 600 * SCALE, "compact CID /W lookup failed")
    cid_w_tbl.add_range(100, 100, 800 * SCALE)
    require(cid_w_tbl.lookup(100) == 800 * SCALE and cid_w_tbl.lookup(200) == 600 * SCALE, "CID /W overlap split failed")
    assert_semantic_failure(
        lambda: cid_w_tbl.add_range(500, 400, 600 * SCALE),
        "inverted CID /W range rejected",
    )
    assert_semantic_failure(
        lambda: cid_w_tbl.add_range(0, 65_536, 600 * SCALE),
        "CID /W range > 65535 rejected",
    )
    perf_cid = CompactCIDWidthTable()
    for r_i in range(4096):
        perf_cid.add_range(r_i * 4, r_i * 4 + 2, 500 * SCALE)
    perf_cid.compile()
    require(
        perf_cid.build_steps <= 4096 * 12,
        f"CID /W sweep-line build exceeded O(R log R) step budget: {perf_cid.build_steps}",
    )
    for q_i in range(0, 16384, 17):
        _ = perf_cid.lookup(q_i)
        require(
            perf_cid.last_lookup_steps <= 15,
            f"CID /W lookup exceeded O(log R) comparisons ({perf_cid.last_lookup_steps} > 15)",
        )
    overflow_cid = CompactCIDWidthTable()
    for r_i in range(65_536):
        overflow_cid.add_range(r_i, r_i, 500 * SCALE)
    assert_semantic_failure(
        lambda: overflow_cid.add_range(0, 0, 600 * SCALE),
        "CID /W > 65536 records rejected before compilation",
    )

    # 9. Zero-width combining mark + overlapping wide-glyph box space-midpoint binary search
    assembled = assemble_line_with_space_midpoints(
        items=[
            (90_000, 96_000, 12_000, 0, "e"),
            (96_000, 96_000, 12_000, 1, "\u0301"),
            (102_000, 108_000, 12_000, 3, "n"),
        ],
        space_boxes=[(96_000, 102_000)],
    )
    require(assembled == "e\u0301 n", f"combining mark + explicit space assembly mismatch: {assembled!r}")
    overlap_assembled = assemble_line_with_space_midpoints(
        items=[
            (0, 10_000, 12_000, 0, "A"),
            (1_000, 2_000, 12_000, 1, "B"),
            (3_000, 4_000, 12_000, 2, "C"),
        ],
        space_boxes=[(2_000, 3_000)],
    )
    require(overlap_assembled == "AB C", f"overlapping wide glyph box dropped valid space: {overlap_assembled!r}")

    # 10. OOXML: XLSX rich inline, space padding, implicit >16384 overflow, pre-materialization sharedStrings bound, DOCX moveFrom & depth origin
    rich_row = decode_xlsx_row_xml(
        '<row r="4">'
        '<c r="A4" t="inlineStr"><is><r><t>Note </t></r><rPh><t>skip</t></rPh><r><t>riche</t></r></is></c>'
        '<c r="B4" t="b"><v>1</v></c>'
        '<c r="C4" t="inlineStr"><is><t>   </t></is></c>'
        "</row>"
    )
    require(rich_row == ["Note riche", "TRUE"], f"XLSX rich inline string decode mismatch: {rich_row}")
    padded_row = decode_xlsx_row_xml('<row r="1"><c r="B1" t="inlineStr"><is><t> padded </t></is></c></row>')
    require(padded_row == ["", " padded "], f"XLSX cell padding must be preserved verbatim: {padded_row}")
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
        "XLSX explicit column XFE (16385 > 16384) rejected",
    )
    assert_semantic_failure(
        lambda: decode_xlsx_row_xml('<row r="1"><c r="XFD1"><v>1</v></c><c><v>2</v></c></row>'),
        "XLSX implicit column prev_col+1 after XFD (16385 > 16384) rejected",
    )
    # Pre-materialization shared-string amplification check (1000 cells x 100KB shared string rejected with 0 copies)
    big_shared = prepare_shared_strings(["X" * 100_000])
    amplified_row_xml = "<row r=\"1\">" + "".join('<c t="s"><v>0</v></c>' for _ in range(1000)) + "</row>"
    assert_semantic_failure(
        lambda: decode_and_admit_xlsx_row_xml(
            amplified_row_xml, shared_table=big_shared, max_output_bytes=1024, overflow_policy="refuse"
        ),
        "XLSX shared-string row amplification refused before materialization",
    )
    trunc_cells, trunc_flag, copied_bytes = decode_and_admit_xlsx_row_xml(
        amplified_row_xml, shared_table=big_shared, max_output_bytes=1024, overflow_policy="truncate_partial"
    )
    require(
        trunc_cells is None and trunc_flag and copied_bytes == 0,
        "XLSX shared-string row amplification under truncate_partial must copy 0 shared bytes",
    )
    # DOCX lowercase w:moveFrom exclusion + w:moveTo inclusion + OPC part normalization + 1-based XML depth origin
    docx_p = decode_docx_paragraph_xml(
        '<w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:moveFromRangeStart/><w:moveFrom><w:r><w:t>old text </w:t></w:r></w:moveFrom><w:moveFromRangeEnd/>"
        "<w:moveTo><w:r><w:t>moved</w:t></w:r></w:moveTo>"
        "<w:del><w:r><w:t>deleted</w:t></w:r></w:del>"
        "<w:r><w:instrText>HYPERLINK</w:instrText></w:r>"
        "<w:r><w:noBreakHyphen/><w:t>here</w:t></w:r>"
        "</w:p>"
    )
    require(docx_p == "moved-here", f"DOCX w:moveFrom exclusion mismatch: {docx_p!r}")
    nested_txbx_paras = decode_docx_paragraphs_xml(
        '<w:body xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:p>"
        "<w:r><w:t>Before</w:t></w:r>"
        "<w:r><w:txbxContent><w:p><w:r><w:t>Inner</w:t></w:r></w:p></w:txbxContent></w:r>"
        "<w:r><w:t>After</w:t></w:r>"
        "</w:p>"
        "</w:body>"
    )
    require(
        nested_txbx_paras == ["Before", "Inner", "After"],
        f"DOCX nested <w:txbxContent><w:p> boundary flush failed: {nested_txbx_paras!r}",
    )
    require(
        normalize_ooxml_part_target("xl", "worksheets/../worksheets/./sheet1.xml") == "xl/worksheets/sheet1.xml",
        "OOXML relative part normalization failed",
    )
    require(
        normalize_ooxml_part_target("ppt", "/ppt/slides/slide2.xml") == "ppt/slides/slide2.xml",
        "OOXML root-anchored part normalization failed",
    )
    assert_semantic_failure(
        lambda: normalize_ooxml_part_target("ppt", "../docProps/core.xml"),
        "OOXML slide Target escaping ppt/ rejected",
    )
    assert_semantic_failure(
        lambda: normalize_ooxml_part_target("xl", "worksheets\\sheet1.xml"),
        "OOXML Target containing backslash rejected",
    )
    assert_semantic_failure(
        lambda: normalize_ooxml_part_target("xl", "//xl/worksheets/sheet1.xml"),
        "OOXML XLSX Target with double leading slash rejected",
    )
    assert_semantic_failure(
        lambda: normalize_ooxml_part_target("ppt", "//ppt/slides/slide2.xml"),
        "OOXML PPTX Target with double leading slash rejected",
    )
    assert_semantic_failure(
        lambda: normalize_ooxml_part_target("xl", "worksheets/sheet1.xml/"),
        "OOXML Target with trailing slash rejected",
    )
    xml_64 = "".join(f"<e{i}>" for i in range(64)) + "ok" + "".join(f"</e{i}>" for i in reversed(range(64)))
    xml_65 = "".join(f"<e{i}>" for i in range(65)) + "deep" + "".join(f"</e{i}>" for i in reversed(range(65)))
    require(check_xml_depth_1based(xml_64, 64) == 64, "64 nested XML elements (root=1) must pass max_object_depth=64")
    assert_semantic_failure(
        lambda: check_xml_depth_1based(xml_65, 64),
        "65 nested XML elements (root=1) must refuse max_object_depth=64",
    )

    # 11. Operator-level PDF page execution vs leaf admission boundary & streaming XML stop boundary
    # Discriminator A: oversized line on Page 1 followed by malformed operator ON SAME Page 1 -> refuses!
    assert_semantic_failure(
        lambda: simulate_pdf_pages_and_admission(
            [[("text", 100_000, "Oversized line"), ("malformed", 0, "")]],
            max_pages=10,
            max_blocks=10,
            max_output_bytes=5,
            overflow_policy="truncate_partial",
        ),
        "intra-page malformed PDF operator takes precedence over same-page output truncation",
    )
    # Discriminator B: out-of-order operators on Page 1 ("Bottom" painted before "Top", plus image) under cap=4,
    # followed by malformed stream on Page 2 -> Page 1 executes completely, sorts "Top" first, admits "Top",
    # rejects "Bottom" whole, and NEVER executes Page 2!
    pdf_txt, pdf_pages, pdf_reasons, pdf_exec = simulate_pdf_pages_and_admission(
        [
            [("text", 200_000, "Bottom"), ("image", 0, ""), ("text", 100_000, "Top")],
            [("malformed", 0, "")],
        ],
        max_pages=10,
        max_blocks=10,
        max_output_bytes=4,
        overflow_policy="truncate_partial",
    )
    require(
        (pdf_txt, len(pdf_pages), pdf_pages[0]["line_count"], pdf_pages[0]["image_count"], pdf_reasons, pdf_exec)
        == ("Top", 1, 1, 1, ["limit_truncated"], 1),
        "page-granular PDF execution + line-granular admission boundary failed",
    )
    # Discriminator C: paginated +2 container reservation when max_blocks=1 rejects first line whole and skips Page 2
    pdf_txt2, pdf_pages2, pdf_reasons2, pdf_exec2 = simulate_pdf_pages_and_admission(
        [[("text", 100_000, "A")], [("malformed", 0, "")]],
        max_pages=10,
        max_blocks=1,
        max_output_bytes=100,
        overflow_policy="truncate_partial",
    )
    require(
        (pdf_txt2, pdf_pages2[0]["line_count"], pdf_reasons2, pdf_exec2) == ("", 0, ["limit_truncated"], 1),
        "paginated +2 container reservation boundary failed",
    )
    # Discriminator D: streaming non-paginated leaf admission stops before trailing malformed XML token
    st_txt, st_blks, st_rsn, st_insp = simulate_streaming_nonpaginated_admission(
        ["AB", "CD", "__MALFORMED_TRAILING_XML__"],
        max_blocks=10,
        max_output_bytes=4,  # "AB" (2) + "\n" (1) + "CD" (2) = 5 > 4
        overflow_policy="truncate_partial",
    )
    require(
        (st_txt, st_blks, st_rsn, st_insp) == ("AB", 1, ["limit_truncated"], 2),
        "streaming non-paginated separator accounting and immediate stop failed",
    )
    # Discriminator E: Phase-5 max_pages precedence over page-local Form XObject cycle / XObject depth under both overflow policies
    # (With max_pages=0 and Page 1 containing a page-local Form XObject cycle or excessive XObject depth:
    #  - under "truncate_partial", stops immediately with 0 executed pages and ["limit_truncated"];
    #  - under "refuse", refuses with limit_exceeded: max_pages rather than cyclic_object_graph / max_xobject_depth!)
    for local_graph_hazard in ("xobject_cycle", "xobject_depth"):
        hz_txt, hz_pages, hz_rsn, hz_exec = simulate_pdf_pages_and_admission(
            [[(local_graph_hazard, 0, "")]],
            max_pages=0,
            max_blocks=10,
            max_output_bytes=100,
            overflow_policy="truncate_partial",
        )
        require(
            (hz_txt, hz_pages, hz_rsn, hz_exec) == ("", [], ["limit_truncated"], 0),
            f"max_pages=0 truncate_partial must stop before page-local {local_graph_hazard}",
        )
        assert_semantic_failure(
            lambda hz=local_graph_hazard: simulate_pdf_pages_and_admission(
                [[(hz, 0, "")]],
                max_pages=0,
                max_blocks=10,
                max_output_bytes=100,
                overflow_policy="refuse",
            ),
            f"max_pages=0 refuse must fail with limit_exceeded: max_pages before page-local {local_graph_hazard}",
            expected_substr="limit_exceeded: max_pages",
        )

    # 12. Disjoint HTML nested-block leaf construction vectors (zero duplicate blockquote/list text, preserved reading order,
    #     and NUL-replacement 3x aggregate byte-floor compatibility)
    require(
        extract_html_leaves_v0("<blockquote><ul><li>A</li></ul></blockquote>") == [("html:list_item", "A")],
        "blockquote wrapping ul/li must emit single disjoint html:list_item leaf without duplicating 'A'",
    )
    require(
        extract_html_leaves_v0("<ul><li>Before<ul><li>Inner</li></ul>After</li></ul>")
        == [("html:list_item", "Before"), ("html:list_item", "Inner"), ("html:list_item", "After")],
        "nested ul/li inside li must flush 'Before' prior to 'Inner' and emit 'After' in document order",
    )
    nul_100_html = "<blockquote><ul><li>" + ("\x00" * 100) + "</li></ul></blockquote>"
    nul_100_leaves = extract_html_leaves_v0(nul_100_html)
    require(
        nul_100_leaves == [("html:list_item", "\ufffd" * 100)] and len(nul_100_html.encode("utf-8")) == 143,
        "143-byte blockquote/ul/li with 100 NULs must emit one 300-byte U+FFFD leaf",
    )
    # Parsed-element WHATWG HTML5 `<body>` merging, implicit `<body>`, and repair controls (`scripting_enabled = true`)
    require(
        extract_html_leaves_v0("<!-- <body> --><p>A</p>") == [("html:paragraph", "A")],
        "comment containing <body> must not suppress root extraction",
    )
    require(
        extract_html_leaves_v0('<p title="<body">A</p>') == [("html:paragraph", "A")],
        "attribute containing <body must not suppress root extraction",
    )
    require(
        extract_html_leaves_v0("<bodyguard><p>A</p></bodyguard>") == [("html:paragraph", "A")],
        "<bodyguard> prefix tag must not match <body>",
    )
    require(
        extract_html_leaves_v0("<body><p>First</p></body><body><p>Second</p></body>")
        == [("html:paragraph", "First"), ("html:paragraph", "Second")],
        "WHATWG HTML5 merges duplicate <body> tags into the single document <body> retaining both paragraphs",
    )
    require(
        extract_html_leaves_v0("<p>Before</p><body><p>After</p></body>")
        == [("html:paragraph", "Before"), ("html:paragraph", "After")],
        "WHATWG HTML5 implicit <body> before explicit <body> retains both Before and After",
    )
    require(
        extract_html_leaves_v0("<body><p>A</p></body><p>B</p>")
        == [("html:paragraph", "A"), ("html:paragraph", "B")],
        "WHATWG HTML5 content after </body> continues inside the single document <body>",
    )
    require(
        extract_html_leaves_v0("<p>A<hr>B") == [("html:paragraph", "A")],
        "WHATWG HTML5 <hr> auto-closes <p>, leaving unowned bare text 'B' outside B_html",
    )
    require(
        extract_html_leaves_v0("<p>A<address>Addr</address>Trailing") == [("html:paragraph", "A")],
        "WHATWG HTML5 <address> auto-closes <p>, excluding non-B_html <address> and trailing unowned text",
    )
    require(
        extract_html_leaves_v0("<p>A<form>Frm</form>Trailing") == [("html:paragraph", "A")],
        "WHATWG HTML5 <form> auto-closes <p>, excluding non-B_html <form> and trailing unowned text",
    )
    require(
        extract_html_leaves_v0("<h1>Head1<h2>Head2</h2>Trailing")
        == [("html:heading", "Head1"), ("html:heading", "Head2")],
        "WHATWG HTML5 nested <h2> auto-closes <h1> so trailing unowned text after </h2> is not absorbed into <h1>",
    )
    require(
        extract_html_leaves_v0("<p>A</br>B</p>") == [("html:paragraph", "A\nB")],
        "WHATWG HTML5 stray </br> end tag acts as <br> start tag",
    )
    # Excluded subtree unmatched/outer end-tag isolation & self-closing non-void `<template/>`, `<script/>`, `<style/>` controls
    require(
        extract_html_leaves_v0("<template></span><p>Secret</p></template><p>Visible</p>") == [("html:paragraph", "Visible")],
        "unmatched end tag inside <template> must not prematurely end excluded subtree",
    )
    require(
        extract_html_leaves_v0("<noscript></div><p>Fallback</p></noscript><p>Main</p>") == [("html:paragraph", "Main")],
        "unmatched end tag inside <noscript> must not prematurely end excluded subtree",
    )
    require(
        extract_html_leaves_v0("<div><template><p>Hidden</p></div></template><p>After</p></div>") == [("html:paragraph", "After")],
        "stray outer end tag inside <template> must not close enclosing <div> or leak hidden template text",
    )
    require(
        extract_html_leaves_v0("<div><noscript><p>HiddenNoscript</p></div></noscript><p>AfterNoscript</p></div>")
        == [("html:paragraph", "AfterNoscript")],
        "stray outer end tag inside <noscript> must not pop <noscript> frame or leak excluded content",
    )
    require(
        extract_html_leaves_v0("<template/><p>InsideUnclosedTemplate</p>") == [],
        "HTML5 non-void <template/> ignores trailing slash and remains open as excluded subtree",
    )
    require(
        extract_html_leaves_v0("<script/><p>NotHtmlInsideScript</p></script><p>AfterScript</p>")
        == [("html:paragraph", "AfterScript")],
        "HTML5 non-void <script/> enters raw script-data mode until </script> and skips script content",
    )
    require(
        extract_html_leaves_v0("<style/><p>NotHtmlInsideStyle</p></style><p>AfterStyle</p>")
        == [("html:paragraph", "AfterStyle")],
        "HTML5 non-void <style/> enters rawtext mode until </style> and skips style content",
    )
    # Preformatted `<pre>` combined trailing whitespace + LF stripping while preserving leading indentation
    require(
        extract_html_leaves_v0("<pre>    X\n   \t\n  </pre>") == [("html:code", "    X")],
        "<pre> ending with LF + whitespace-only lines must strip combined trailing whitespace while preserving leading indentation",
    )
    # HTML5 implied paragraph closures (`<li>`, `<dd>`, `<dt>`, `<ul>`, `<dl>`), button scope, `<select>`, foster parenting, quirks vs no-quirks `<table>`, and adoption agency
    for html_case, expected_leaves, case_desc in (
        ("<p>A<li>B</li>C", [("html:paragraph", "A"), ("html:list_item", "B")], "<li> closes open <p> so trailing bare text C stays outside B_html"),
        ("<p>A<dd>B</dd>C", [("html:paragraph", "A")], "<dd> closes open <p> and keeps <dd>/trailing bare text outside B_html"),
        ("<p>A<dt>B</dt>C", [("html:paragraph", "A")], "<dt> closes open <p> and keeps <dt>/trailing bare text outside B_html"),
        ("<p>A<ul><li>B</li></ul>C", [("html:paragraph", "A"), ("html:list_item", "B")], "<ul> closes open <p> before list items"),
        ("<p>A<dl><dt>T<dd>D</dl>C", [("html:paragraph", "A")], "<dl>/<dt>/<dd> closes open <p>"),
        ("<p><li>A<li>B", [("html:list_item", "A"), ("html:list_item", "B")], "consecutive <li> elements close empty <p> and sibling <li>"),
        ("<p>A<button>B</p>C</button>D", [("html:paragraph", "A B"), ("html:paragraph", "C D")], "</p> inside <button> respects button scope by inserting empty inner <p></p>"),
        ("<p>A<select><p>Hidden</p></select>B</p>", [("html:paragraph", "A Hidden B")], "in-select insertion mode ignores <p>/</p> tags while retaining inner text"),
        ("<table><p>Fostered</p><tr><td><p>Cell</p></td></tr></table>", [("html:paragraph", "Fostered"), ("html:paragraph", "Cell")], "foster parenting moves misnested <p> before <table>"),
        ("<table><tr><td><p>Cell</p></td></tr><p>Note</p></table>", [("html:paragraph", "Note"), ("html:paragraph", "Cell")], "foster parenting after closed <tr> places outside-cell <p>Note</p> before <table> ahead of <p>Cell</p>"),
        ("<table><tr><td><p>Cell</p></td></tr><p>Note1</p><tbody><p>Note2</p></tbody></table>", [("html:paragraph", "Note1"), ("html:paragraph", "Note2"), ("html:paragraph", "Cell")], "multiple foster-parented paragraphs across table sections preserve insertion order ahead of <table>"),
        ("<!DOCTYPE html><p>A<table><tr><td><p>Cell</p></td></tr></table>B", [("html:paragraph", "A"), ("html:paragraph", "Cell")], "no-quirks <table> closes open <p>"),
        ("<p>A<table><tr><td><p>Cell</p></td></tr></table>B</p>", [("html:paragraph", "A"), ("html:paragraph", "Cell"), ("html:paragraph", "B")], "quirks-mode <table> without DOCTYPE keeps outer <p> open"),
        ("<b><p>BoldPara</b>TrailingInPara</p>", [("html:paragraph", "BoldPara TrailingInPara")], "adoption agency splits misnested formatting element without losing trailing paragraph text"),
        # Script-data escaped and double-escaped state transitions
        ("<p>A<script><!--<script></script><p>Hidden</p></script>B</p>", [("html:paragraph", "A B")], "HTML5 script double-escaped state keeps inner </script> and markup inside excluded <script>"),
        ("<script><!--\n<script><p>Fake</p></script>\n--></script><p>Real</p>", [("html:paragraph", "Real")], "multi-line double-escaped script block closed after --> keeps Fake excluded"),
        ("<script><!--<script--><script></script><p>OutsideAfterReconsumeClose</p>", [("html:paragraph", "OutsideAfterReconsumeClose")], "<script--> reconsumes '-' to exit escaped mode on --> so </script> closes script without entering double-escaped state"),
        # RCDATA (`<textarea>`, `<title>`), RAWTEXT (`<xmp>`, `<iframe>`, `<noembed>`, `<noframes>`, `<noscript>`), and `<plaintext>`
        ("<p><textarea><p>LiteralInTextarea</p>&amp;</textarea></p>", [("html:paragraph", "<p>LiteralInTextarea</p>&")], "<textarea> RCDATA treats markup literally while decoding character references"),
        ("<title><p>InTitle</p></title><p>Body</p>", [("html:paragraph", "Body")], "<title> RCDATA in <head> keeps inner tags literal and outside <body>"),
        ("<xmp><p>InXmp</p></xmp><p>AfterXmp</p>", [("html:paragraph", "AfterXmp")], "<xmp> RAWTEXT keeps inner <p> literal outside B_html"),
        ("<p>A<xmp><p>LiteralXmp&amp;</p></xmp>B", [("html:paragraph", "A")], "<xmp> closes open <p> and enters RAWTEXT without entity decoding"),
        ("<p>A<iframe><p>InIframe</p></iframe>B</p>", [("html:paragraph", "A <p>InIframe</p> B")], "<iframe> RAWTEXT inside <p> keeps inner markup as literal text"),
        ("<p>A<noembed><p>InNoembed</p></noembed>B</p>", [("html:paragraph", "A <p>InNoembed</p> B")], "<noembed> RAWTEXT inside <p> keeps inner markup as literal text"),
        ("<noframes><p>InNoframes</p></noframes><p>AfterNoframes</p>", [("html:paragraph", "AfterNoframes")], "<noframes> RAWTEXT in <head> does not leak inner markup"),
        ("<p>Before<plaintext><p>InPlaintext", [("html:paragraph", "Before")], "<plaintext> closes <p> and consumes remainder of document as raw plaintext"),
        # Position-preserving ASCII case folding around U+0130 ('İ') before and inside rawtext/script elements
        ("<p>A<noscript>İ</noscript>B</p>", [("html:paragraph", "A B")], "U+0130 inside <noscript> must not shift end-tag offset"),
        ("<p>İ<noscript>X</noscript>B</p>", [("html:paragraph", "İ B")], "U+0130 before <noscript> must not shift end-tag offset"),
        ("<div>İİİ<script>İİİ<p>Hidden</p></script><p>VisibleAfterDottedI</p></div>", [("html:paragraph", "VisibleAfterDottedI")], "U+0130 before and inside <script> preserves closing boundary"),
        # Quoted '>' inside rawtext/script/style end-tag attributes
        ('<p>A<noscript>x</noscript foo=">">B</p>', [("html:paragraph", "A B")], "double-quoted '>' inside </noscript> attribute must not terminate end tag early"),
        ('<p>A<script>x</script bar=\'>\' baz=">">B</p>', [("html:paragraph", "A B")], "single- and double-quoted '>' inside </script> attributes consumed cleanly"),
        ('<p>A<style>x</style media="(a > b)">B</p>', [("html:paragraph", "A B")], "quoted '>' inside </style> attribute consumed cleanly"),
        # Strict ASCII numeric character references & saturating large-digit accumulation (no Unicode digit decoding or 4300-digit ValueError)
        ("<p>&#٦٥;</p>", [("html:paragraph", "&#٦٥;")], "Arabic-Indic digits in decimal charref remain literal text"),
        ("<p>&#x４１;</p>", [("html:paragraph", "&#x４１;")], "fullwidth digits in hex charref remain literal text"),
        ("<p>&#²;</p>", [("html:paragraph", "&#²;")], "Unicode superscript digit in numeric charref remains literal text without ValueError"),
        ("<p>&#١٢٨٥١٢;</p>", [("html:paragraph", "&#١٢٨٥١٢;")], "non-ASCII decimal digits never decode to emoji"),
        ("<p>X&#١;&#x１２;Y</p>", [("html:paragraph", "X&#١;&#x１２;Y")], "non-ASCII numeric charrefs never drop text via control-char hygiene"),
        ("<p>&#" + ("9" * 4301) + ";</p>", [("html:paragraph", "\ufffd")], "4301-digit decimal charref saturates to U+FFFD without ValueError"),
        ("<p>&#" + ("0" * 4301) + "65;</p>", [("html:paragraph", "A")], "4301 leading zeros before 65 decodes to 'A' without ValueError"),
        ("<p>&#x" + ("0" * 4301) + "41;</p>", [("html:paragraph", "A")], "4301 leading zeros before hex 41 decodes to 'A' without ValueError"),
        ("<p>&#x" + ("F" * 4301) + ";</p>", [("html:paragraph", "\ufffd")], "4301-digit hex charref saturates to U+FFFD without ValueError"),
        # Exact HTML5 DOCTYPE quirks-mode public/system triggers & bogus-DOCTYPE force-quirks flag transitions
        ('<!DOCTYPE html PUBLIC "-//AdvaSoft Ltd//DTD HTML 3.0 asWedit + extensions//EN"><p>A<table></table>B</p>', [("html:paragraph", "A B")], "AdvaSoft legacy PUBLIC prefix enables quirks mode so <table> does not close <p>"),
        ('<!DOCTYPE html PUBLIC "-//W3C//DTD HTML Experimental 970421//EN"><p>A<table></table>B</p>', [("html:paragraph", "A B")], "W3C Experimental 970421 PUBLIC prefix enables quirks mode"),
        ('<!DOCTYPE html PUBLIC "-//netscapex"><p>A<table></table>B</p>', [("html:paragraph", "A")], "unknown '-//netscapex' PUBLIC id does not false-match Netscape quirks prefix"),
        ('<!DOCTYPE html PUBLIC "-//IETF//DTD HTMLbogus//EN"><p>A<table></table>B</p>', [("html:paragraph", "A")], "unknown '-//IETF//DTD HTMLbogus//EN' PUBLIC id does not false-match IETF quirks prefix"),
        ('<!DOCTYPE html PUBLIC "x" "http://www.ibm.com/data/dtd/v11/ibmxhtml1-transitional.dtd"><p>A<table></table>B</p>', [("html:paragraph", "A B")], "IBM transitional SYSTEM id triggers quirks mode independently of unrelated PUBLIC id"),
        ('<!DOCTYPE html SYSTEM "x" junk><p>A<table></table>B</p>', [("html:paragraph", "A")], "trailing junk after completed SYSTEM id enters bogus DOCTYPE without setting force-quirks"),
    ):
        got_leaves = extract_html_leaves_v0(html_case)
        require(got_leaves == expected_leaves, f"{case_desc}: got {got_leaves}, expected {expected_leaves}")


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
    require(len(reasons) == len(set(reasons)), f"{label}: duplicate entries in quality.reasons: {reasons}")
    require(reasons == sorted(reasons), f"{label}: quality.reasons not in ascending ASCII order: {reasons}")
    expected_q_status = "complete" if not reasons else "partial"
    require(
        quality.get("status") == expected_q_status,
        f"{label}: quality.status {quality.get('status')!r} inconsistent with reasons {reasons}",
    )

    if "limit_truncated" not in reasons:
        require(cutoff_cause == "none", f"{label}: non-truncated document given cutoff_cause={cutoff_cause}")
    else:
        require(cutoff_cause in ("max_pages", "mid_page"), f"{label}: truncated document missing cutoff_cause")

    paginated = expected_format_kind in ("pdf", "pptx")
    if paginated:
        require("pages" in doc, f"{label}: paginated format requires pages[]")
        if expected_format_kind == "pptx":
            allowed_reasons = {"image_only_pages", "limit_truncated"}
        else:
            allowed_reasons = {"image_only_pages", "limit_truncated", "uncertain_reading_order", "undecodable_glyphs"}
    else:
        require("pages" not in doc, f"{label}: non-paginated format must omit pages[]")
        allowed_reasons = {"limit_truncated"}

    illegal_reasons = set(reasons) - allowed_reasons
    require(
        not illegal_reasons,
        f"{label}: quality.reasons {sorted(illegal_reasons)} forbidden for format {expected_format_kind!r}",
    )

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
    last_xlsx_sheet_idx = -1
    last_xlsx_row_1based = 0
    xlsx_sheet_meta: dict[int, tuple[str, str]] = {}
    xlsx_seen_parts: set[str] = set()
    pptx_slide_para_counts: dict[str, int] = {}
    last_text_start_line = 0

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
            sname_str = str(loc["sheet_name"])
            check_allowed_scalars(sname_str, f"{label}:{bid}:sheet_name")
            sname_bytes = len(sname_str.encode("utf-8"))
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
                check_normalized_ooxml_part(str(loc["part"]), "ppt/", f"{label}:{bid}")
                pptx_slide_para_counts[bid] = 0
        else:
            require(bkind in allowed_leaves, f"{label}:{bid}: leaf kind {bkind} forbidden for {expected_format_kind}")
            leaf_idx = len(leaves)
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
                    p_meta = pages_by_num[pnum]
                    bx0, by0, bx1, by1 = loc["bbox_mpt"]  # type: ignore[misc]
                    require(
                        bx1 >= 0 and bx0 <= p_meta["width_mpt"] and by1 >= 0 and by0 <= p_meta["height_mpt"],
                        f"{label}:{bid}: pdf:line bbox {loc['bbox_mpt']} has zero intersection with page box",
                    )
                elif bkind == "pptx:paragraph":
                    require(loc["slide"] == pnum, f"{label}:{bid}: loc.slide {loc['slide']} != parent {pid}")
                    check_normalized_ooxml_part(str(loc["part"]), "ppt/", f"{label}:{bid}")
                    parent_part = str(containers[pid]["loc"]["part"])  # type: ignore[index]
                    require(
                        loc["part"] == parent_part,
                        f"{label}:{bid}: pptx:paragraph part {loc['part']!r} != slide container part {parent_part!r}",
                    )
                    exp_p_idx = pptx_slide_para_counts[pid]
                    require(
                        loc["paragraph_index"] == exp_p_idx,
                        f"{label}:{bid}: pptx paragraph_index {loc['paragraph_index']} != expected {exp_p_idx}",
                    )
                    pptx_slide_para_counts[pid] = exp_p_idx + 1

            elif bkind in (
                "xml:text",
                "markdown:heading",
                "markdown:paragraph",
                "markdown:list_item",
                "markdown:code",
                "html:heading",
                "html:paragraph",
                "html:list_item",
                "html:code",
                "html:blockquote",
            ):
                require(
                    loc["index"] == leaf_idx,
                    f"{label}:{bid}: {loc['kind']}.index {loc['index']} != emitted leaf index {leaf_idx}",
                )

            elif bkind == "docx:paragraph":
                require(
                    loc["part"] == "word/document.xml",
                    f"{label}:{bid}: docx:locator.part {loc['part']!r} != 'word/document.xml'",
                )
                require(
                    loc["paragraph_index"] == leaf_idx,
                    f"{label}:{bid}: docx paragraph_index {loc['paragraph_index']} != emitted leaf index {leaf_idx}",
                )

            elif bkind == "xlsx:row":
                part_str = str(loc["part"])
                sname_str = str(loc["sheet_name"])
                s_idx = int(loc["sheet_index"])  # type: ignore[arg-type]
                r_1b = int(loc["row_1based"])  # type: ignore[arg-type]
                check_normalized_ooxml_part(part_str, "xl/", f"{label}:{bid}")
                require(s_idx >= 0 and s_idx >= last_xlsx_sheet_idx, f"{label}:{bid}: decreasing sheet_index {s_idx}")
                if s_idx > last_xlsx_sheet_idx:
                    require(part_str not in xlsx_seen_parts, f"{label}:{bid}: duplicate worksheet part {part_str!r} across sheets")
                    xlsx_seen_parts.add(part_str)
                    xlsx_sheet_meta[s_idx] = (part_str, sname_str)
                    last_xlsx_sheet_idx = s_idx
                    last_xlsx_row_1based = 0
                else:
                    require(
                        xlsx_sheet_meta[s_idx] == (part_str, sname_str),
                        f"{label}:{bid}: inconsistent (part, sheet_name) within sheet_index={s_idx}",
                    )
                require(
                    r_1b >= 1 and r_1b > last_xlsx_row_1based,
                    f"{label}:{bid}: non-increasing XLSX row_1based {r_1b} after {last_xlsx_row_1based}",
                )
                last_xlsx_row_1based = r_1b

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

            elif loc["kind"] == "text:locator":
                s_line = int(loc["start_line"])  # type: ignore[arg-type]
                require(s_line >= 1 and s_line >= last_text_start_line, f"{label}:{bid}: decreasing text start_line {s_line}")
                if "end_line" in loc:
                    require(int(loc["end_line"]) >= s_line, f"{label}:{bid}: end_line < start_line")  # type: ignore[arg-type]
                last_text_start_line = s_line

    cursor = 0
    for idx, leaf in enumerate(leaves):
        require(str(leaf["id"]) == f"b{idx}", f"{label}: non-monotonic leaf id {leaf['id']}")
        leaf_text = str(leaf["text"])
        leaf_kind = str(leaf["kind"])
        check_allowed_scalars(leaf_text, f"{label}:{leaf['id']}")
        if leaf_kind == "pdf:line":
            require(
                leaf_text != "" and leaf_text == leaf_text.strip(" \t"),
                f"{label}:{leaf['id']}: pdf:line text is empty or has untrimmed space/tab padding: {leaf_text!r}",
            )
        elif leaf_kind == "xlsx:row":
            require(leaf_text.strip(TRIM_WS) != "", f"{label}:{leaf['id']}: xlsx:row text is whitespace-only")
        elif leaf_kind in ("markdown:code", "html:code"):
            require(
                leaf_text.strip(TRIM_WS) != ""
                and not leaf_text.startswith("\n")
                and not leaf_text.endswith((" ", "\t", "\n")),
                f"{label}:{leaf['id']}: {leaf_kind} text is whitespace-only or has leading LF or trailing whitespace: {leaf_text!r}",
            )
        else:
            require(
                leaf_text != "" and leaf_text == leaf_text.strip(TRIM_WS),
                f"{label}:{leaf['id']}: {leaf_kind} text is empty or has untrimmed whitespace: {leaf_text!r}",
            )
        leaf_bytes = leaf_text.encode("utf-8")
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
            require(
                is_exact_int(p.get("width_mpt"))
                and p["width_mpt"] >= 1
                and is_exact_int(p.get("height_mpt"))
                and p["height_mpt"] >= 1,
                f"{label}: page {idx} non-positive dimensions ({p.get('width_mpt')}, {p.get('height_mpt')})",
            )
            require(p.get("rotation_deg") in (0, 90, 180, 270), f"{label}: page {idx} invalid rotation {p.get('rotation_deg')}")
            for cnt_key in ("line_count", "utf8_bytes", "scalar_count", "image_count", "unmapped_glyph_count"):
                require(is_exact_int(p.get(cnt_key)) and p[cnt_key] >= 0, f"{label}: page {idx} bad {cnt_key}={p.get(cnt_key)}")
            if expected_format_kind == "pptx":
                require(p["rotation_deg"] == 0, f"{label}: pptx slide {idx} must have rotation_deg=0, got {p['rotation_deg']}")
                require(
                    p["unmapped_glyph_count"] == 0,
                    f"{label}: pptx slide {idx} must have unmapped_glyph_count=0, got {p['unmapped_glyph_count']}",
                )
                require(
                    p["width_mpt"] == pages_list[0]["width_mpt"] and p["height_mpt"] == pages_list[0]["height_mpt"],
                    f"{label}: pptx slide {idx} dimensions ({p['width_mpt']}x{p['height_mpt']}) disagree with presentation slide 1 ({pages_list[0]['width_mpt']}x{pages_list[0]['height_mpt']})",
                )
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
        if expected_format_kind == "pdf" and "uncertain_reading_order" in reasons:
            # Per §4.4–4.5, uncertain_reading_order requires >= 1 surviving ink glyph (G_ink) on a walked page.
            # Any completed page with line_count == 0 had 0 surviving ink glyphs; only a page with line_count > 0
            # or a final walked page interrupted by mid-page output truncation (which had >= 1 candidate line) can have G_ink.
            can_have_ink_glyph = any(p["line_count"] > 0 for p in pages_list) or (
                cutoff_cause == "mid_page" and total_pages >= 1
            )
            require(
                can_have_ink_glyph,
                f"{label}: spurious uncertain_reading_order with zero emitted lines and no mid-page line cutoff",
            )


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


def min_pdf_line_glyphs(line_text: str) -> int:
    """Exact position-aware minimum positioned glyphs required to assemble a pdf:line under the <= 32 scalar/glyph cap (§4.2, §4.5).
    Under §4.5, surviving line items consist exclusively of ink glyphs (containing >= 1 scalar outside {' ', '\\t'}) and explicit
    tab glyphs (all '\\t' or mixed '\\t' + ' '); pure-space glyphs (' '+) never become line items (they only record midpoint evidence
    for synthesizing at most one isolated single space between two adjacent line items). If no valid segmentation exists (for example,
    >= 63 consecutive spaces between two ink scalars, since adjacent ink items can carry at most 31 trailing + 31 leading spaces),
    raise ControlFailure immediately."""
    n = len(line_text)
    if n == 0:
        return 1
    inf = n + 2
    dp = [inf] * (n + 1)
    dp[0] = 0
    for pos in range(n):
        if dp[pos] >= inf:
            continue
        g = dp[pos] + 1
        if g > dp[n]:
            continue
        limit = min(n, pos + 32)
        has_non_space = False
        for end in range(pos + 1, limit + 1):
            if line_text[end - 1] != " ":
                has_non_space = True
            if not has_non_space:
                continue
            if g < dp[end]:
                dp[end] = g
            if (
                end < n
                and 0 < end < n - 1
                and line_text[end] == " "
                and line_text[end - 1] not in (" ", "\t")
                and line_text[end + 1] not in (" ", "\t")
            ):
                if g < dp[end + 1]:
                    dp[end + 1] = g
    require(
        dp[n] < inf,
        f"impossible pdf:line {line_text[:48]!r} (len={n}): unreachable under <= 32 scalars/glyph and §4.5 non-space item rule",
    )
    return max(1, dp[n])


def min_xml_encoded_bytes(text: str) -> int:
    """Encoding-independent lower bound on source XML bytes (valid across UTF-8, UTF-16LE, UTF-16BE, and character entities)."""
    return sum(1 if ord(ch) < 0x80 else (2 if ord(ch) <= 0xFFFF else 4) for ch in text)


def _check_ooxml_stream_and_ratio_bounds(
    stem: str,
    fmt_kind: str,
    *,
    stream_mins: list[int],
    min_total_decoded: int,
    max_possible_streams: int,
    input_bytes: int,
    budgets: dict[str, int],
) -> None:
    """Verify OOXML per-stream, aggregate-total, stream-count capacity, and Central-Directory decompression-ratio/grace
    ceilings (§2.2, §5.4) across all outcome=='ok' bundles (complete and truncated)."""
    min_single = max(stream_mins)
    require(
        budgets["max_decoded_stream_bytes"] >= min_single,
        f"{stem}: {fmt_kind} requires max_decoded_stream_bytes >= {min_single}, got {budgets['max_decoded_stream_bytes']}",
    )
    require(
        budgets["max_total_decoded_bytes"] >= min_total_decoded,
        f"{stem}: {fmt_kind} requires max_total_decoded_bytes >= {min_total_decoded}, got {budgets['max_total_decoded_bytes']}",
    )
    max_aggregate_by_streams = max_possible_streams * budgets["max_decoded_stream_bytes"]
    require(
        min_total_decoded <= max_aggregate_by_streams,
        f"{stem}: {fmt_kind} required decoded bytes ({min_total_decoded}) exceed {max_possible_streams} opened streams * max_decoded_stream_bytes ({max_aggregate_by_streams})",
    )
    compressed_avail = max(0, input_bytes - 22)
    grace = budgets["decompression_ratio_grace_bytes"]
    ratio = budgets["max_decompression_ratio"]
    ratio_ceiling = max(grace, compressed_avail * ratio)
    require(
        min_single <= ratio_ceiling,
        f"{stem}: {fmt_kind} required stream bytes ({min_single}) exceed decompression-ratio/grace ceiling ({ratio_ceiling})",
    )
    over_grace_sum = sum(m for m in stream_mins if m > grace)
    if over_grace_sum > 0:
        require(
            over_grace_sum <= compressed_avail * ratio,
            f"{stem}: {fmt_kind} over-grace decoded streams ({over_grace_sum}) exceed archive compressed ratio capacity ({compressed_avail * ratio})",
        )
    # Sound aggregate ratio/grace upper bound across all max_possible_streams opened XML streams (with grace == 0,
    # reduces strictly to min_total_decoded <= compressed_avail * ratio).
    max_total_under_ratio = max_possible_streams * grace + compressed_avail * ratio
    require(
        min_total_decoded <= max_total_under_ratio,
        f"{stem}: {fmt_kind} required aggregate decoded bytes ({min_total_decoded}) exceed archive ratio/grace capacity ({max_total_under_ratio})",
    )


def _min_streaming_xml_prefix_tags(k_cands: int, max_depth: int) -> int | None:
    """Exact minimum consumed tag bytes in a valid streaming XML prefix that flushes k_cands >= 1 non-empty candidate leaves
    without exceeding 1-based element nesting depth max_depth (root == depth 1, §1.4, §2.2).
    - Open tag <x> (depth d -> d + 1 <= max_depth): 3 bytes, 1 post-root flush boundary.
    - Close tag </x> (depth d -> d - 1 >= 1, or 0 if final): 4 bytes, 1 flush boundary AND decrements depth so a subsequent
      3-byte open tag <x> can follow (alternating </x> + <x> costs 7 bytes per 2 boundaries = 3.5 bytes/boundary, beating
      4-byte self-closing <x/> boundaries after the depth cap is reached!)."""
    if max_depth < 1 or k_cands < 1:
        return None
    if max_depth == 1:
        # Only <r>L1</r> can flush at depth 1; a second leaf requires a child element at depth 2.
        return 7 if k_cands == 1 else None
    d_open = min(max_depth, k_cands + 1)
    rem = k_cands - (d_open - 1)
    return 3 * d_open + 7 * (rem // 2) + 4 * (rem % 2)


def _ooxml_residual_single_stream_bytes(
    *,
    stream_mins: list[int],
    active_idx: int,
    input_bytes: int,
    budgets: dict[str, int],
) -> int:
    """Exact maximum additional decoded XML bytes available inside `stream_mins[active_idx]` above its already-reserved
    `stream_mins[active_idx]` minimum, jointly respecting `max_decoded_stream_bytes`, `max_total_decoded_bytes`,
    per-stream ratio/grace ceiling, and archive-wide over-grace compressed capacity `(input_bytes - 22) * max_decompression_ratio`."""
    curr = stream_mins[active_idx]
    total_curr = sum(stream_mins)
    compressed_avail = max(0, input_bytes - 22)
    grace = budgets["decompression_ratio_grace_bytes"]
    ratio = budgets["max_decompression_ratio"]
    ratio_cap = compressed_avail * ratio

    rem_single = budgets["max_decoded_stream_bytes"] - curr
    rem_total = budgets["max_total_decoded_bytes"] - total_curr
    rem_per_stream_ratio = max(grace, ratio_cap) - curr

    other_over_grace = sum(m for idx, m in enumerate(stream_mins) if idx != active_idx and m > grace)
    if other_over_grace == 0:
        max_active_archive_ratio = max(grace, ratio_cap)
    else:
        rem_ratio_cap = ratio_cap - other_over_grace
        max_active_archive_ratio = rem_ratio_cap if rem_ratio_cap > grace else grace
    rem_archive_ratio = max_active_archive_ratio - curr
    return max(0, min(rem_single, rem_total, rem_per_stream_ratio, rem_archive_ratio))


def _check_xlsx_literal_stream_packing(
    stem: str,
    *,
    sheet_order: list[str],
    sheet_mins: dict[str, int],
    sheet_lit_counts: dict[str, dict[str, int]],
    lit_enc_bytes: dict[str, int],
    can_use_shared: bool,
    input_bytes: int,
    budgets: dict[str, int],
    need_mid_page_overflow_from: int | None = None,
) -> tuple[int, int]:
    """Exact, stack-safe, occurrence-aware, indivisibility-aware, and joint cross-worksheet feasibility solver for XLSX
    literal placement that enforces single-stream, `max_total_decoded_bytes`, and positive-grace/zero-grace archive-wide
    decompression-ratio constraints **simultaneously within ONE consistent placement solution**!

    When `need_mid_page_overflow_from` (`min_needed_cand_utf8 >= 1`) is supplied (`resolved_cause == "mid_page"`), also
    verifies within the **same** placement solution that the remaining residual decoded capacity on the active last
    worksheet (`sheet_order[-1]`) and/or `xl/sharedStrings.xml` (when permitted by `max_archive_entries`) can materialize
    a rejected candidate row of at least `need_mid_page_overflow_from` UTF-8 bytes!

    Returns `(min_total_decoded, max_feasible_cand_row_utf8)` across all feasible joint placements."""
    stream_cap_raw = budgets["max_decoded_stream_bytes"]
    total_cap_raw = budgets["max_total_decoded_bytes"]
    grace = budgets["decompression_ratio_grace_bytes"]
    ratio = budgets["max_decompression_ratio"]
    compressed_avail = max(0, input_bytes - 22)
    ratio_cap = compressed_avail * ratio
    eff_single_cap = min(stream_cap_raw, max(grace, ratio_cap))

    mandatory_3 = [15, 15, 15]
    mandatory_over_grace = sum(m for m in mandatory_3 if m > grace)
    base_framing_total = 45 + sum(sheet_mins[sp] for sp in sheet_order)
    lit_utf8_len = {lit: len(lit.encode("utf-8")) for lit in lit_enc_bytes}
    has_any_1byte_lit = any(m == 1 for m in lit_enc_bytes.values())

    for sp in sheet_order:
        require(
            sheet_mins[sp] <= eff_single_cap,
            f"{stem}: xlsx worksheet {sp} base framing ({sheet_mins[sp]}) exceeds single-stream ceiling ({eff_single_cap})",
        )

    def exact_max_cand_row_from_state(
        *,
        s_load: int,
        sh_stream_bytes: int,
        tot_archive: int,
        og_archive: int,
        max_shared_lit_utf8: int,
    ) -> int:
        """Exact, sparse-column-aware (`<= 16,383` tabs from `<c r="XFD...">`) and post-growth over-grace-validated
        upper bound on the UTF-8 byte length of a rejected candidate XLSX row achievable from a specific placement state:
          - `s_load`: current decoded byte floor of the active last worksheet (already reserving `+11` `<row>` and `+15` `<c><v>0</v></c>`)
          - `sh_stream_bytes`: current decoded byte floor of `xl/sharedStrings.xml` (`0` if unopened so far, else `>= 11 + payload`)
          - `tot_archive`: current total decoded bytes across all opened XLSX streams (including `s_load` and `sh_stream_bytes`)
          - `og_archive`: current over-grace decoded byte sum `sum(m for m in streams if m > grace)`
          - `max_shared_lit_utf8`: maximum UTF-8 byte length among literals **actually placed in `xl/sharedStrings.xml`** in THIS state (`0` if none)!"""
        if s_load > eff_single_cap or sh_stream_bytes > eff_single_cap or tot_archive > total_cap_raw or og_archive > ratio_cap:
            return -1

        og_others = og_archive - (s_load if s_load > grace else 0) - (sh_stream_bytes if sh_stream_bytes > grace else 0)
        tot_others = tot_archive - s_load - sh_stream_bytes

        def max_sh_given_s(s_new: int, require_sh_open: bool) -> int:
            """Exact maximum valid post-growth `sh_new` given proposed `s_new >= s_load`, enforcing single-stream, total,
            AND exact post-growth over-grace archive ratio `(og_others + og(s_new) + og(sh_new) <= ratio_cap)`!
            Returns `-1` if `s_new` itself (with current `sh_stream_bytes` / `11` if `require_sh_open`) is infeasible."""
            if s_new < s_load or s_new > eff_single_cap:
                return -1
            s_new_og = s_new if s_new > grace else 0
            if og_others + s_new_og > ratio_cap:
                return -1
            sh_floor = max(sh_stream_bytes, 11 if require_sh_open else 0)
            if sh_floor > eff_single_cap:
                return -1
            max_by_tot = total_cap_raw - (tot_others + s_new)
            if max_by_tot < sh_floor:
                return -1
            rem_rat = ratio_cap - (og_others + s_new_og)
            # `sh_new` is ratio-valid iff `(sh_new <= grace) or (sh_new <= rem_rat)` <=> `sh_new <= max(grace, rem_rat)`!
            max_by_rat = rem_rat if rem_rat > grace else grace
            sh_lim = min(eff_single_cap, max_by_tot, max_by_rat)
            return sh_lim if sh_lim >= sh_floor else -1

        # 1. Inline-only growth on the active last worksheet (`sh_new = sh_stream_bytes`):
        # Binary-search or direct exact max `s_new` with `sh_stream_bytes` unchanged:
        sh_fixed_og = sh_stream_bytes if sh_stream_bytes > grace else 0
        rem_rat_for_s_only = ratio_cap - (og_others + sh_fixed_og)
        max_s_by_rat = rem_rat_for_s_only if rem_rat_for_s_only > grace else grace
        max_s_only = min(eff_single_cap, total_cap_raw - (tot_others + sh_stream_bytes), max_s_by_rat)
        if max_s_only < s_load:
            return -1
        rem_last_only = max_s_only - s_load
        # Even a single cell placed at column XFD (`<c r="XFD2"><v>0</v></c>`, +9 bytes for ` r="XFD2"`, or `<c r="XFD1">` +8 bytes;
        # conservatively even 0 extra bytes if `rem_last_only >= 8`, or bound sparse tabs conservatively by `16_383` unconditionally since
        # `<row><c r="XFD1"><v>0</v></c></row>` is 34 bytes and `sheet_mins` reserved `15 + 11 + 15 = 41` bytes? Wait: `<worksheet><sheetData>`
        # + `</sheetData></worksheet>` is 46 bytes in UTF-8, whereas `sheet_mins` only charged `15` root bytes, so `16_383` sparse tab bytes
        # (`cells = ["", ..., "", val]` with `C_last = 16384`) require ZERO extra worksheet cell elements!).
        best_cand = 16_383 + 1 + (3 * rem_last_only) // 2

        if not can_use_shared:
            return best_cand

        # 2. Reuse an ALREADY-SHARED literal (`max_shared_lit_utf8 >= 1` ACTUALLY placed in `xl/sharedStrings.xml` in THIS placement state!)
        #    INCLUDING mixed rows combining `ct_sh` shared-string cells (`1 <= ct_sh <= 16,384`) AND `0` or `1` inline cell carrying residual
        #    inline XML bytes (`rem_inline_after = rem_last_only - 15 * ce_total`, since adding an extra cell frame `<c><v>0</v></c>` costs
        #    15 worksheet bytes whether shared or inline)!
        if sh_stream_bytes > 0 and max_shared_lit_utf8 >= 1:
            max_ce_reuse = min(16_383, rem_last_only // 15)
            # Option 2a: pure shared-string reuse across `1 + max_ce_reuse` cells
            ct_pure = 1 + max_ce_reuse
            rem_after_pure = rem_last_only - 15 * max_ce_reuse
            # Even when all `ct_pure` cells are created (`<= 16,384`), if `ct_pure < 16,384` any leftover `rem_after_pure < 15` cannot add
            # another `<c>` element, OR if we replace ONE of the `ct_pure` cells with an inline cell, we replace `max_shared_lit_utf8`
            # with `1 + (3 * (rem_last_only - 15 * (ct_pure - 1))) // 2`! Let's check BOTH:
            # - `ct_sh` shared cells + `0` inline cells (`ct_sh = ct_pure`): `16_383 + ct_pure * max_shared_lit_utf8`
            # - `ct_sh` shared cells + `1` inline cell (`1 + ct_sh = ct_total <= ct_pure`, using `ce_tot = ct_sh` extra cells, so `ct_sh` in `0 .. max_ce_reuse`):
            #   total UTF-8 = `16_383 + ct_sh * max_shared_lit_utf8 + 1 + (3 * (rem_last_only - 15 * ct_sh)) // 2`!
            #   Since each `+1` on `ct_sh` adds `max_shared_lit_utf8` and subtracts `~22.5` inline UTF-8 bytes (`15 * 1.5`), this linear
            #   function attains its maximum at one of its endpoints `ct_sh = 0` (pure inline, already in `best_cand`) or `ct_sh = max_ce_reuse`
            #   (and `max_ce_reuse - 1` for floor parity)!
            best_cand = max(best_cand, 16_383 + ct_pure * max_shared_lit_utf8)
            for ct_sh_mix in {max_ce_reuse, max(0, max_ce_reuse - 1)}:
                if ct_sh_mix >= 1 and (ct_sh_mix + 1) <= 16_384:
                    rem_inline_mix = rem_last_only - 15 * ct_sh_mix
                    if rem_inline_mix >= 0:
                        inline_u8_mix = 1 + (3 * rem_inline_mix) // 2
                        best_cand = max(best_cand, 16_383 + ct_sh_mix * max_shared_lit_utf8 + inline_u8_mix)

        # 3. Synthesize a NEW `<si><t>...</t></si>` entry inside `xl/sharedStrings.xml` (+15 tag bytes + `si_xml >= 1` payload bytes,
        # opening `sharedStrings.xml` with `>= 11` root bytes if `sh_stream_bytes == 0`) and reference it across `ct = 1 + ce <= 16,384` cells
        # (`s_new = s_load + 15 * ce`, plus any leftover inline bytes on one extra inline cell if `sh_new` hits `eff_single_cap` first!),
        # evaluating EVERY integer `ce` in `0 .. max_valid_ce` (`<= 16,383`, `< 0.5 ms` in Python — ZERO missed budget-transition breakpoints!):
        sh_base_open = sh_stream_bytes if sh_stream_bytes > 0 else 11
        max_sh_at_ce0 = max_sh_given_s(s_load, True)
        if max_sh_at_ce0 >= sh_base_open + 16:
            max_ce_cap = min(16_383, (eff_single_cap - s_load) // 15)
            for ce in range(max_ce_cap + 1):
                s_new = s_load + 15 * ce
                max_sh_new = max_sh_given_s(s_new, True)
                if max_sh_new < sh_base_open + 16:
                    break
                si_xml = max_sh_new - sh_base_open - 15
                si_u8 = max(1, (3 * si_xml) // 2)
                ct = 1 + ce
                best_cand = max(best_cand, 16_383 + ct * si_u8)
                # Also check mixed `ct` references to the new `<si>` (when `max_sh_new == eff_single_cap` capped `sharedStrings`!) + 1 inline cell
                # consuming any remaining worksheet/total/ratio headroom above `s_new + 15` and `max_sh_new`:
                if ct < 16_384 and max_sh_new == eff_single_cap:
                    sh_cap_og = eff_single_cap if eff_single_cap > grace else 0
                    rem_rat_mix = ratio_cap - (og_others + sh_cap_og)
                    max_s_mix_rat = rem_rat_mix if rem_rat_mix > grace else grace
                    max_s_with_full_sh = min(eff_single_cap, total_cap_raw - (tot_others + eff_single_cap), max_s_mix_rat)
                    rem_inline_extra = max_s_with_full_sh - (s_new + 15)
                    if rem_inline_extra >= 0:
                        best_cand = max(best_cand, 16_383 + ct * si_u8 + 1 + (3 * rem_inline_extra) // 2)

        return best_cand

    all_lits = sorted(
        {lit for sp in sheet_order for lit in sheet_lit_counts[sp] if lit_enc_bytes[lit] > 1},
        key=lambda x: (-lit_enc_bytes[x], x),
    )
    if not all_lits:
        base_streams = mandatory_3 + [sheet_mins[sp] for sp in sheet_order]
        require(
            base_framing_total <= total_cap_raw,
            f"{stem}: xlsx base framing ({base_framing_total}) exceeds max_total_decoded_bytes ({total_cap_raw})",
        )
        over_g_base = sum(m for m in base_streams if m > grace)
        if over_g_base > 0:
            require(
                over_g_base <= ratio_cap,
                f"{stem}: xlsx over-grace decoded streams ({over_g_base}) exceed archive compressed ratio capacity ({ratio_cap})",
            )
        max_cand_b = (
            exact_max_cand_row_from_state(
                s_load=sheet_mins[sheet_order[-1]],
                sh_stream_bytes=0,
                tot_archive=base_framing_total,
                og_archive=over_g_base,
                max_shared_lit_utf8=1 if has_any_1byte_lit else 0,
            )
            if sheet_order
            else 0
        )
        if need_mid_page_overflow_from is not None:
            require(
                max_cand_b >= need_mid_page_overflow_from,
                f"{stem}: impossible limit_truncated claim (max feasible XLSX row {max_cand_b} < required {need_mid_page_overflow_from})",
            )
        return base_framing_total, max_cand_b

    if not can_use_shared:
        # No xl/sharedStrings.xml permitted by max_archive_entries: EVERY occurrence on EVERY worksheet MUST be inline!
        no_shared_sheets: list[int] = []
        for sp in sheet_order:
            inline_extra_sp = sum(
                cnt * (lit_enc_bytes[lit] - 1)
                for lit, cnt in sheet_lit_counts[sp].items()
                if lit_enc_bytes[lit] > 1
            )
            inline_req = sheet_mins[sp] + inline_extra_sp
            require(
                inline_req <= eff_single_cap,
                f"{stem}: xlsx worksheet {sp} without sharedStrings requires >= {inline_req} decoded bytes (including repeated inline occurrences), exceeding stream ceiling ({eff_single_cap})",
            )
            no_shared_sheets.append(inline_req)
        full_no_shared_streams = mandatory_3 + no_shared_sheets
        no_shared_total = sum(full_no_shared_streams)
        require(
            no_shared_total <= total_cap_raw,
            f"{stem}: xlsx without sharedStrings requires >= {no_shared_total} aggregate decoded bytes, exceeding max_total_decoded_bytes ({total_cap_raw})",
        )
        over_g_no_shared = sum(m for m in full_no_shared_streams if m > grace)
        if over_g_no_shared > 0:
            require(
                over_g_no_shared <= ratio_cap,
                f"{stem}: xlsx without sharedStrings over-grace decoded bytes ({over_g_no_shared}) exceed archive compressed ratio capacity ({ratio_cap})",
            )
        max_cand_ns = exact_max_cand_row_from_state(
            s_load=no_shared_sheets[-1],
            sh_stream_bytes=0,
            tot_archive=no_shared_total,
            og_archive=over_g_no_shared,
            max_shared_lit_utf8=0,
        )
        if need_mid_page_overflow_from is not None:
            require(
                max_cand_ns >= need_mid_page_overflow_from,
                f"{stem}: impossible limit_truncated claim without sharedStrings (max feasible XLSX row {max_cand_ns} < required {need_mid_page_overflow_from})",
            )
        return no_shared_total, max_cand_ns

    # xl/sharedStrings.xml IS permitted by max_archive_entries (root <sst></sst> >= 11 bytes; each entry <si><t>LIT</t></si> >= m bytes).
    rem_by_sheet = {sp: eff_single_cap - sheet_mins[sp] for sp in sheet_order}
    shared_cap = max(0, eff_single_cap - 11)

    inline_cost_by_sheet: dict[str, dict[str, int]] = {sp: {} for sp in sheet_order}
    sheets_of_lit: dict[str, list[str]] = {lit: [] for lit in all_lits}
    for sp in sheet_order:
        for lit, cnt in sheet_lit_counts[sp].items():
            ext = lit_enc_bytes[lit] - 1
            if ext > 0:
                ic = cnt * ext
                inline_cost_by_sheet[sp][lit] = ic
                sheets_of_lit[lit].append(sp)

    forced_shared: set[str] = set()
    for lit in all_lits:
        for sp in sheets_of_lit[lit]:
            if inline_cost_by_sheet[sp][lit] > rem_by_sheet[sp]:
                forced_shared.add(lit)
                break

    forced_shared_cost = sum(lit_enc_bytes[lit] for lit in forced_shared)
    forced_shared_max_utf8 = max((lit_utf8_len[lit] for lit in forced_shared), default=0)
    require(
        forced_shared_cost <= shared_cap,
        f"{stem}: xlsx literals forced into sharedStrings ({forced_shared_cost}) exceed sharedStrings stream ceiling ({eff_single_cap})",
    )
    rem_shared_after_forced = shared_cap - forced_shared_cost

    single_sheet_lits: dict[str, list[str]] = {sp: [] for sp in sheet_order}
    multi_sheet_lits: list[str] = []
    for lit in all_lits:
        if lit in forced_shared:
            continue
        sps = sheets_of_lit[lit]
        if len(sps) == 1:
            single_sheet_lits[sps[0]].append(lit)
        elif len(sps) >= 2:
            multi_sheet_lits.append(lit)

    # For each worksheet `sp`, compute Pareto options `(sh_add, u_inline, max_unpicked_sh_utf8)`:
    # - When `need_mid_page_overflow_from is None` (complete bundle), `max_unpicked_sh_utf8` is irrelevant (`0`), and 2D `(u, v)`
    #   Pareto dominance with binary multiplicity splitting is 100% exact!
    # - When `need_mid_page_overflow_from is not None` (`mid_page` truncation), tracking `max_unpicked_sh_utf8` (the exact maximum
    #   UTF-8 byte length among `single_sheet_lits[sp]` that were NOT placed inline, i.e., ACTUALLY placed in `sharedStrings.xml`!)
    #   is trivial by processing `lits_sp` in descending `lit_utf8_len` order: the FIRST unpicked item determines `max_unpicked_sh_utf8`
    #   for the entire suffix! Thus states with `max_unpicked_sh_utf8 == 0` (all larger items placed inline so far) vs states with
    #   a fixed `first_unpicked_u8 > 0` partition cleanly, and `(u_bad >= u_good, v_bad <= v_good, max_u8_bad <= max_u8_good)` dominance
    #   preserves exact shared-literal membership without ever reusing an inline-only literal!
    frontier_by_sheet: dict[str, tuple[int, list[tuple[int, int, int]]]] = {}
    FRONTIER_BUDGET = 200_000

    for sp in sheet_order:
        lits_sp = single_sheet_lits[sp]
        cap_sp = rem_by_sheet[sp]
        total_sh = sum(lit_enc_bytes[lit] for lit in lits_sp)
        if not lits_sp:
            frontier_by_sheet[sp] = (0, [(0, 0, 0)])
            continue

        if need_mid_page_overflow_from is None:
            items = [(inline_cost_by_sheet[sp][lit], lit_enc_bytes[lit]) for lit in lits_sp if inline_cost_by_sheet[sp][lit] <= cap_sp]
            if not items:
                frontier_by_sheet[sp] = (total_sh, [(0, 0, 0)])
                continue
            pair_counts: dict[tuple[int, int], int] = {}
            for pair in items:
                pair_counts[pair] = pair_counts.get(pair, 0) + 1
            comp_items: list[tuple[int, int]] = []
            for (iw, sw), cnt in sorted(pair_counts.items(), reverse=True):
                k = 1
                rem_c = cnt
                while rem_c > 0:
                    take = min(k, rem_c)
                    if take * iw <= cap_sp:
                        comp_items.append((take * iw, take * sw))
                    rem_c -= take
                    k <<= 1
            frontier2d: list[tuple[int, int]] = [(0, 0)]
            for iw, sw in comp_items:
                shifted = [(u + iw, v + sw) for u, v in frontier2d if u + iw <= cap_sp]
                if not shifted:
                    continue
                merged_f: list[tuple[int, int]] = []
                i = j = 0
                n_f, n_sh = len(frontier2d), len(shifted)
                max_v = -1
                while i < n_f or j < n_sh:
                    if j >= n_sh or (
                        i < n_f
                        and (
                            frontier2d[i][0] < shifted[j][0]
                            or (frontier2d[i][0] == shifted[j][0] and frontier2d[i][1] >= shifted[j][1])
                        )
                    ):
                        cand = frontier2d[i]
                        i += 1
                    else:
                        cand = shifted[j]
                        j += 1
                    if cand[1] > max_v:
                        if merged_f and merged_f[-1][0] == cand[0]:
                            merged_f[-1] = cand
                        else:
                            merged_f.append(cand)
                        max_v = cand[1]
                require(
                    len(merged_f) <= FRONTIER_BUDGET,
                    f"{stem}: xlsx knapsack Pareto frontier exceeded deterministic budget ({len(merged_f)} > {FRONTIER_BUDGET}); refusing inconclusive bundle",
                )
                frontier2d = merged_f
            frontier_by_sheet[sp] = (total_sh, [(u, v, 0) for u, v in frontier2d])
        else:
            # Truncated bundle (`need_mid_page_overflow_from is not None`): track exact `max_unpicked_sh_utf8`!
            # Group `lits_sp` by `(lit_utf8_len[lit], inline_cost_by_sheet[sp][lit], lit_enc_bytes[lit])` in descending UTF-8 length:
            grp_counts: dict[tuple[int, int, int], int] = {}
            for lit in lits_sp:
                g_key = (lit_utf8_len[lit], inline_cost_by_sheet[sp][lit], lit_enc_bytes[lit])
                grp_counts[g_key] = grp_counts.get(g_key, 0) + 1

            # Map `max_sh_u8 -> 2D Pareto list of (u_inline, v_shared_saved)`!
            by_max_u8: dict[int, list[tuple[int, int]]] = {0: [(0, 0)]}

            def merge_2d_pareto(base_list: list[tuple[int, int]], add_list: list[tuple[int, int]]) -> list[tuple[int, int]]:
                if not base_list:
                    return add_list
                if not add_list:
                    return base_list
                merged_p: list[tuple[int, int]] = []
                i = j = 0
                nb, na = len(base_list), len(add_list)
                mv = -1
                while i < nb or j < na:
                    if j >= na or (
                        i < nb
                        and (
                            base_list[i][0] < add_list[j][0]
                            or (base_list[i][0] == add_list[j][0] and base_list[i][1] >= add_list[j][1])
                        )
                    ):
                        c = base_list[i]
                        i += 1
                    else:
                        c = add_list[j]
                        j += 1
                    if c[1] > mv:
                        if merged_p and merged_p[-1][0] == c[0]:
                            merged_p[-1] = c
                        else:
                            merged_p.append(c)
                        mv = c[1]
                return merged_p

            for (u8_len, iw, sw), cnt in sorted(grp_counts.items(), reverse=True):
                # For a group of `cnt` identical items `(u8_len, iw, sw)`:
                # - Taking ALL `cnt` items inline (`cnt * iw <= cap_sp`) leaves `max_sh_u8` UNCHANGED (`mu -> mu`)!
                # - Taking `t` in `0 .. cnt - 1` items inline leaves `>= 1` item unpicked (so it goes to `sharedStrings`!),
                #   which updates `max_sh_u8` to `mu if mu > 0 else u8_len` (since groups are processed in descending `u8_len`!).
                next_by_u8: dict[int, list[tuple[int, int]]] = {}
                # 1) All `cnt` items inline (only possible if `cnt * iw <= cap_sp`):
                if cnt * iw <= cap_sp:
                    all_iw, all_sw = cnt * iw, cnt * sw
                    for mu, plist in by_max_u8.items():
                        sh_all = [(u + all_iw, v + all_sw) for u, v in plist if u + all_iw <= cap_sp]
                        if sh_all:
                            next_by_u8[mu] = merge_2d_pareto(next_by_u8.get(mu, []), sh_all)

                # 2) `0 .. cnt - 1` items inline (binary-split `cnt - 1` items if `cnt >= 2`!):
                max_partial = min(cnt - 1, cap_sp // iw if iw > 0 else cnt - 1)
                if max_partial >= 0:
                    # Build partial frontier from `by_max_u8` mapped to `target_mu = mu if mu > 0 else u8_len`:
                    seeded_by_target: dict[int, list[tuple[int, int]]] = {}
                    for mu, plist in by_max_u8.items():
                        t_mu = mu if mu > 0 else u8_len
                        seeded_by_target[t_mu] = merge_2d_pareto(seeded_by_target.get(t_mu, []), plist)
                    # Apply binary-split bundles totaling `max_partial` (`0 .. max_partial` items inline):
                    rem_p = max_partial
                    k = 1
                    bundles: list[tuple[int, int]] = []
                    while rem_p > 0:
                        take = min(k, rem_p)
                        bundles.append((take * iw, take * sw))
                        rem_p -= take
                        k <<= 1
                    for t_mu, plist in seeded_by_target.items():
                        cur_p = plist
                        for biw, bsw in bundles:
                            sh_b = [(u + biw, v + bsw) for u, v in cur_p if u + biw <= cap_sp]
                            if sh_b:
                                cur_p = merge_2d_pareto(cur_p, sh_b)
                        next_by_u8[t_mu] = merge_2d_pareto(next_by_u8.get(t_mu, []), cur_p)

                # Prune across `t_mu` descending (a state at larger `mu_hi >= mu_lo` with `u_hi <= u_lo` and `v_hi >= v_lo` dominates `(u_lo, v_lo, mu_lo)`!)
                pruned_by_u8: dict[int, list[tuple[int, int]]] = {}
                dom_envelope: list[tuple[int, int]] = []
                total_states_sp = 0
                for mu in sorted(next_by_u8, reverse=True):
                    kept: list[tuple[int, int]] = []
                    for u, v in next_by_u8[mu]:
                        # Check if dominated by `dom_envelope` (which is sorted by `u` ascending, `v` strictly ascending):
                        # Binary search largest `eu <= u` in `dom_envelope`
                        lo_d, hi_d = 0, len(dom_envelope) - 1
                        max_ev = -1
                        while lo_d <= hi_d:
                            mid_d = (lo_d + hi_d) // 2
                            if dom_envelope[mid_d][0] <= u:
                                max_ev = dom_envelope[mid_d][1]
                                lo_d = mid_d + 1
                            else:
                                hi_d = mid_d - 1
                        if max_ev >= v:
                            continue
                        kept.append((u, v))
                    if kept:
                        pruned_by_u8[mu] = kept
                        total_states_sp += len(kept)
                        dom_envelope = merge_2d_pareto(dom_envelope, kept)
                require(
                    total_states_sp <= FRONTIER_BUDGET,
                    f"{stem}: xlsx truncation Pareto frontier exceeded budget ({total_states_sp} > {FRONTIER_BUDGET}); refusing inconclusive bundle",
                )
                by_max_u8 = pruned_by_u8

            flat_frontier = sorted(
                [(u, v, mu) for mu, plist in by_max_u8.items() for (u, v) in plist],
                key=lambda x: (x[0], -x[1], -x[2]),
            )
            frontier_by_sheet[sp] = (total_sh, flat_frontier)

    def min_shared_from_frontier(sp: str, cap_sp: int) -> int:
        total_sh, frontier = frontier_by_sheet[sp]
        best_v = 0
        for u, v, _ in frontier:
            if u > cap_sp:
                break
            if v > best_v:
                best_v = v
        return total_sh - best_v

    base_single_min = {sp: min_shared_from_frontier(sp, rem_by_sheet[sp]) for sp in sheet_order}
    total_base_single_min = sum(base_single_min.values())
    require(
        total_base_single_min <= rem_shared_after_forced,
        f"{stem}: xlsx joint literal overflow ({forced_shared_cost + total_base_single_min}) exceeds sharedStrings stream ceiling ({eff_single_cap})",
    )

    def evaluate_leaf_multi_assignment(
        used_inline_multi: dict[str, int],
        shared_used_multi: int,
        max_multi_shared_utf8: int,
    ) -> tuple[bool, int, int]:
        """Given a fixed valid placement of `forced_shared` + `multi_sheet_lits` (with exact maximum shared UTF-8 literal length
        `max(forced_shared_max_utf8, max_multi_shared_utf8)` from forced + multi-sheet shared items), combine the per-sheet
        Pareto frontiers across `sheet_order` to test whether ANY single-sheet assignment simultaneously satisfies stream,
        aggregate total, exact over-grace archive ratio, AND (when truncated) sparse-aware & shared-membership-aware candidate sizing!"""
        base_sh_payload = forced_shared_cost + shared_used_multi
        base_max_sh_u8 = max(forced_shared_max_utf8, max_multi_shared_utf8, 1 if has_any_1byte_lit else 0)
        max_sh_add_allowed = rem_shared_after_forced - shared_used_multi
        if max_sh_add_allowed < 0:
            return False, 0, -1

        # State tuple across sheets `0 .. S-2`: `(sh_add_sum, streams_total_excl_shared, over_g_excl_shared, max_sh_u8)`
        acc_states: list[tuple[int, int, int, int]] = [(0, 45, mandatory_over_grace, base_max_sh_u8)]
        last_idx = len(sheet_order) - 1

        for s_i, sp in enumerate(sheet_order):
            cap_rem_sp = rem_by_sheet[sp] - used_inline_multi[sp]
            if cap_rem_sp < 0:
                return False, 0, -1
            total_sh_sp, frontier = frontier_by_sheet[sp]
            sp_opts: list[tuple[int, int, int, int]] = []
            for u, v, mu in frontier:
                if u > cap_rem_sp:
                    break
                sh_add = total_sh_sp - v
                if sh_add > max_sh_add_allowed:
                    continue
                s_load = sheet_mins[sp] + used_inline_multi[sp] + u
                s_og = s_load if s_load > grace else 0
                sp_opts.append((sh_add, s_load, s_og, mu))
            if not sp_opts:
                return False, 0, -1

            if s_i < last_idx:
                next_map: dict[tuple[int, int], list[tuple[int, int]]] = {}
                for sh_a, tot_a, og_a, mu_a in acc_states:
                    for sh_o, s_load, s_og, mu_o in sp_opts:
                        ns = sh_a + sh_o
                        if ns > max_sh_add_allowed:
                            continue
                        nt = tot_a + s_load
                        if nt > total_cap_raw:
                            continue
                        nog = og_a + s_og
                        if nog > ratio_cap:
                            continue
                        nmu = mu_a if mu_a >= mu_o else mu_o
                        bkey = (ns, nmu)
                        bucket = next_map.get(bkey)
                        if bucket is None:
                            next_map[bkey] = [(nt, nog)]
                        else:
                            dominated = False
                            cleaned: list[tuple[int, int]] = []
                            for et, eog in bucket:
                                if et <= nt and eog <= nog:
                                    dominated = True
                                    break
                                if not (nt <= et and nog <= eog):
                                    cleaned.append((et, eog))
                            if not dominated:
                                cleaned.append((nt, nog))
                                next_map[bkey] = cleaned
                if not next_map:
                    return False, 0, -1
                pruned_states: list[tuple[int, int, int, int]] = []
                # Prune within each `nmu` across ascending `ns`
                by_nmu: dict[int, list[tuple[int, int, int]]] = {}
                for (ns, nmu), bucket in next_map.items():
                    for nt, nog in bucket:
                        by_nmu.setdefault(nmu, []).append((ns, nt, nog))
                for nmu, triples in by_nmu.items():
                    best_pareto_2d: list[tuple[int, int]] = []
                    for ns, nt, nog in sorted(triples):
                        if any(pt <= nt and pog <= nog for pt, pog in best_pareto_2d):
                            continue
                        best_pareto_2d = [(pt, pog) for pt, pog in best_pareto_2d if not (nt <= pt and nog <= pog)]
                        best_pareto_2d.append((nt, nog))
                        pruned_states.append((ns, nt, nog, nmu))
                require(
                    len(pruned_states) <= FRONTIER_BUDGET,
                    f"{stem}: xlsx cross-sheet aggregate state budget exceeded ({len(pruned_states)} > {FRONTIER_BUDGET})",
                )
                acc_states = pruned_states
            else:
                feasible_any = False
                min_tot_found = total_cap_raw + 1
                max_cand_found = -1
                for sh_a, tot_a, og_a, mu_a in acc_states:
                    for sh_o, s_load, s_og, mu_o in sp_opts:
                        ns = sh_a + sh_o
                        if ns > max_sh_add_allowed:
                            continue
                        sh_payload = base_sh_payload + ns
                        sh_stream_bytes = (11 + sh_payload) if sh_payload > 0 else 0
                        if sh_stream_bytes > eff_single_cap:
                            continue
                        tot_archive = tot_a + s_load + sh_stream_bytes
                        if tot_archive > total_cap_raw:
                            continue
                        sh_og = sh_stream_bytes if sh_stream_bytes > grace else 0
                        og_archive = og_a + s_og + sh_og
                        if og_archive > ratio_cap:
                            continue

                        if need_mid_page_overflow_from is not None:
                            actual_max_sh_u8 = (mu_a if mu_a >= mu_o else mu_o) if sh_stream_bytes > 0 else (1 if has_any_1byte_lit else 0)
                            cand_best = exact_max_cand_row_from_state(
                                s_load=s_load,
                                sh_stream_bytes=sh_stream_bytes,
                                tot_archive=tot_archive,
                                og_archive=og_archive,
                                max_shared_lit_utf8=actual_max_sh_u8,
                            )
                            if cand_best < need_mid_page_overflow_from:
                                continue
                            if cand_best > max_cand_found:
                                max_cand_found = cand_best
                        else:
                            max_cand_found = 0

                        feasible_any = True
                        if tot_archive < min_tot_found:
                            min_tot_found = tot_archive
                return feasible_any, (min_tot_found if feasible_any else 0), max_cand_found
        return False, 0, -1

    if not multi_sheet_lits:
        ok_single, min_tot_single, max_cand_single = evaluate_leaf_multi_assignment({sp: 0 for sp in sheet_order}, 0, 0)
        require(
            ok_single,
            f"{stem}: no XLSX literal placement satisfies joint stream ({eff_single_cap}), total ({total_cap_raw}), ratio ({ratio_cap}), and truncation constraints",
        )
        return min_tot_single, max_cand_single

    # Explicit ITERATIVE DFS stack over `multi_sheet_lits` (ZERO Python recursion — immune to RecursionError even on 10,000+
    # overlapping literals across worksheets!)
    multi_sorted = sorted(
        multi_sheet_lits,
        key=lambda l: (-sum(inline_cost_by_sheet[sp][l] for sp in sheets_of_lit[l]), -lit_enc_bytes[l], l),
    )
    n_multi = len(multi_sorted)
    suffix_min_multi_tot = [0] * (n_multi + 1)
    for idx in range(n_multi - 1, -1, -1):
        l_cur = multi_sorted[idx]
        min_l_tot = min(
            lit_enc_bytes[l_cur],
            sum(inline_cost_by_sheet[sp][l_cur] for sp in sheets_of_lit[l_cur]),
        )
        suffix_min_multi_tot[idx] = suffix_min_multi_tot[idx + 1] + min_l_tot
    min_single_tot_all = sum(
        min(
            frontier_by_sheet[sp][0] + min((u - v for u, v, _ in frontier_by_sheet[sp][1]), default=0),
            frontier_by_sheet[sp][0],
        )
        for sp in sheet_order
    )

    NODE_BUDGET = 50_000
    nodes_visited = 0
    used_inline_curr = {sp: 0 for sp in sheet_order}
    found_feasible = False
    best_min_tot = total_cap_raw + 1
    best_max_cand = -1

    # Stack entries: `(idx, phase, shared_used_multi, max_multi_shared_utf8)`
    stack: list[tuple[int, int, int, int]] = [(0, 0, 0, 0)]
    while stack:
        idx, phase, sh_multi, mu_multi = stack.pop()
        if phase == 2:
            lit = multi_sorted[idx]
            for sp in sheets_of_lit[lit]:
                used_inline_curr[sp] -= inline_cost_by_sheet[sp][lit]
            continue

        if phase == 0:
            nodes_visited += 1
            require(
                nodes_visited <= NODE_BUDGET,
                f"{stem}: xlsx multi-sheet joint literal verification exceeded node budget ({NODE_BUDGET}); refusing inconclusive bundle",
            )
            if sh_multi + total_base_single_min > rem_shared_after_forced:
                continue
            curr_tot_floor = (
                base_framing_total
                + forced_shared_cost
                + sh_multi
                + sum(used_inline_curr.values())
                + (11 if (forced_shared_cost + sh_multi + total_base_single_min) > 0 else 0)
                + suffix_min_multi_tot[idx]
                + min_single_tot_all
            )
            if curr_tot_floor > total_cap_raw:
                continue

            if idx == n_multi:
                ok_leaf, leaf_tot, leaf_cand = evaluate_leaf_multi_assignment(used_inline_curr, sh_multi, mu_multi)
                if ok_leaf:
                    found_feasible = True
                    best_min_tot = min(best_min_tot, leaf_tot)
                    best_max_cand = max(best_max_cand, leaf_cand)
                    break
                continue

            lit = multi_sorted[idx]
            sh_w = lit_enc_bytes[lit]
            lit_u8 = lit_utf8_len[lit]
            sps = sheets_of_lit[lit]
            can_share = (sh_multi + sh_w + total_base_single_min) <= rem_shared_after_forced
            can_inline_all = all(used_inline_curr[sp] + inline_cost_by_sheet[sp][lit] <= rem_by_sheet[sp] for sp in sps)

            if can_inline_all:
                stack.append((idx, 1, sh_multi, mu_multi))
            if can_share:
                stack.append((idx + 1, 0, sh_multi + sh_w, mu_multi if mu_multi >= lit_u8 else lit_u8))
        elif phase == 1:
            lit = multi_sorted[idx]
            for sp in sheets_of_lit[lit]:
                used_inline_curr[sp] += inline_cost_by_sheet[sp][lit]
            stack.append((idx, 2, sh_multi, mu_multi))
            stack.append((idx + 1, 0, sh_multi, mu_multi))

    require(
        found_feasible,
        f"{stem}: no consistent joint sharedStrings/inline allocation satisfies stream ({eff_single_cap}), total ({total_cap_raw}), ratio ({ratio_cap}), and truncation constraints",
    )
    return best_min_tot, best_max_cand


def _check_mid_page_truncation_feasibility(
    stem: str,
    *,
    emitted_blocks: int,
    emitted_leaves: int,
    emitted_bytes: int,
    new_container: int,
    max_cand_leaf_bytes: int,
    budgets: dict[str, int],
) -> None:
    require(max_cand_leaf_bytes >= 1, f"{stem}: truncation claimed but maximum feasible rejected leaf is < 1 byte")
    sep_bytes = 0 if emitted_leaves == 0 else 1
    blocks_needed = new_container + 1
    can_exceed_blocks = (emitted_blocks + blocks_needed) > budgets["max_blocks"]
    can_exceed_bytes = (emitted_bytes + sep_bytes + max_cand_leaf_bytes) > budgets["max_output_bytes"]
    require(
        can_exceed_blocks or can_exceed_bytes,
        f"{stem}: impossible limit_truncated claim (blocks {emitted_blocks}+{blocks_needed} <= {budgets['max_blocks']} "
        f"and max feasible bytes {emitted_bytes}+{sep_bytes}+{max_cand_leaf_bytes} <= {budgets['max_output_bytes']})",
    )
VALID_FORMAT_FAMILIES: dict[str, set[str]] = {
    "pdf": {"pdf"},
    "ooxml": {"docx", "xlsx", "pptx"},
    "text": {"markdown", "html", "xml"},
    "unknown": {"unknown"},
}


GO_V02_IMPLEMENTED_FORMATS = frozenset({"pdf", "docx", "xlsx", "pptx", "xml"})
RUST_V02_IMPLEMENTED_FORMATS = frozenset({"pdf", "docx", "xlsx", "pptx", "xml", "markdown", "html"})


def check_engine_tree_format_dispatch(
    stem: str,
    rec: dict[str, object],
    *,
    fmt_kind: str,
    outcome: str,
    refusal_code: str | None = None,
) -> None:
    """Enforce ADR-0007 and text-assembly-v0.md §2.2 / §5.6 tree-capability dispatch rules:
    - In `0.2.x` (`version.startswith("0.2.")`):
      * Go (`tree == "go"`) unconditionally compiles `{pdf, docx, xlsx, pptx, xml}` (no Cargo feature flags to disable them)
        and leaves `{markdown, html}` unimplemented in tree (`format_not_implemented_in_tree`, after Phase-1 `max_input_bytes`).
      * Rust (`tree == "rust"`) implements all 7 formats `{pdf, docx, xlsx, pptx, xml, markdown, html}` behind Cargo features
        (`pdf`, `ooxml`, `text` — so `format_disabled` is valid when a feature is disabled, whereas `format_not_implemented_in_tree`
        is never valid on Rust `0.2.x`)."""
    eng: dict[str, object] = rec["engine"]  # type: ignore[assignment]
    tree = str(eng.get("tree", ""))
    ver = str(eng.get("version", ""))
    if not ver.startswith("0.2."):
        return
    if tree == "go":
        if outcome == "ok":
            require(
                fmt_kind in GO_V02_IMPLEMENTED_FORMATS,
                f"{stem}: Go engine v{ver} does not implement {fmt_kind!r} (must refuse format_not_implemented_in_tree)",
            )
        else:
            if fmt_kind in ("markdown", "html"):
                require(
                    refusal_code in ("max_input_bytes", "format_not_implemented_in_tree"),
                    f"{stem}: Go engine v{ver} refusal on unimplemented {fmt_kind!r} must be max_input_bytes or format_not_implemented_in_tree, got {refusal_code!r}",
                )
            elif fmt_kind in GO_V02_IMPLEMENTED_FORMATS:
                require(
                    refusal_code not in ("format_not_implemented_in_tree", "format_disabled"),
                    f"{stem}: Go engine v{ver} unconditionally implements {fmt_kind!r} and cannot refuse with {refusal_code!r}",
                )
    elif tree == "rust":
        if outcome == "refused" and fmt_kind in RUST_V02_IMPLEMENTED_FORMATS:
            require(
                refusal_code != "format_not_implemented_in_tree",
                f"{stem}: Rust engine v{ver} implements {fmt_kind!r} (use format_disabled when a Cargo feature is disabled, never format_not_implemented_in_tree)",
            )


def check_format_descriptor(stem: str, fmt: dict[str, object], *, allow_unknown: bool) -> tuple[str, str]:
    fam = str(fmt.get("family", ""))
    knd = str(fmt.get("kind", ""))
    require(fam in VALID_FORMAT_FAMILIES and knd in VALID_FORMAT_FAMILIES[fam], f"{stem}: invalid format {fmt}")
    if not allow_unknown:
        require(fam != "unknown", f"{stem}: outcome='ok' forbids format.family='unknown'")
    if fam != "pdf":
        require("container_version" not in fmt, f"{stem}: non-pdf format forbids container_version")
    return fam, knd


def check_ok_bundle_semantics(
    stem: str,
    rec: dict[str, object],
    doc: dict[str, object],
    lim_obj: dict[str, object],
    cov: dict[str, object] | None = None,
    expected_subject_uri: str | None = None,
) -> None:
    require(rec.get("outcome") == "ok" and "refusal" not in rec, f"{stem}: bad ok receipt envelope")
    fmt_family, fmt_kind = check_format_descriptor(stem, rec["format"], allow_unknown=False)  # type: ignore[arg-type]
    check_engine_tree_format_dispatch(stem, rec, fmt_kind=fmt_kind, outcome="ok")
    posture: dict[str, object] = rec["security_posture"]  # type: ignore[assignment]
    if posture.get("state") == "unencrypted":
        require(set(posture.keys()) == {"state"}, f"{stem}: extra fields on unencrypted posture")
    elif posture.get("state") == "encrypted":
        require(fmt_family == "pdf", f"{stem}: encrypted outcome='ok' restricted to pdf")
        _require_authenticated_pdf_posture(stem, posture)
    else:
        raise ControlFailure(f"{stem}: outcome='ok' forbids security_posture.state={posture.get('state')!r}")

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
        require(cov is not None and expected_subject_uri is not None, f"{stem}: paginated ok bundle missing coverage")
        resolved_cause = check_coverage_profile(
            stem,
            cov,  # type: ignore[arg-type]
            doc,
            expected_subject_uri,  # type: ignore[arg-type]
            lim_obj=lim_obj,
        )
        check_document_invariants(doc, fmt_kind, f"{stem}.document.json", cutoff_cause=resolved_cause)
        expected_total = int(cov["claims"][0]["volume"]["expected"])  # type: ignore[index]
        leaves = [b for b in doc["blocks"] if "children" not in b]  # type: ignore[union-attr]
        total_cand_leaves = len(leaves) + (1 if resolved_cause == "mid_page" else 0)

        if fmt_kind == "pdf":
            require(input_bytes >= 8, f"{stem}: valid PDF requires input_bytes >= 8, got {input_bytes}")
            min_objects = 2 + expected_total
            require(
                budgets["max_objects"] >= min_objects,
                f"{stem}: PDF with {expected_total} enumerated pages requires max_objects >= {min_objects}, got {budgets['max_objects']}",
            )
            require(
                budgets["max_object_depth"] >= 2,
                f"{stem}: valid PDF requires max_object_depth >= 2, got {budgets['max_object_depth']}",
            )
            leaves_by_page: dict[int, list[dict[str, object]]] = {idx: [] for idx in range(1, len(pages) + 1)}
            for lf in leaves:
                p_idx = int(lf["loc"]["page"])  # type: ignore[index]
                leaves_by_page[p_idx].append(lf)

            admitted_and_unmapped_glyphs = 0
            min_glyphs = 0
            min_ops = 0
            for idx, p in enumerate(pages, start=1):
                emitted_line_glyphs = sum(min_pdf_line_glyphs(str(lf["text"])) for lf in leaves_by_page[idx])
                admitted_and_unmapped_glyphs += emitted_line_glyphs + p["unmapped_glyph_count"]
                rejected_mid_page_glyph = 1 if (resolved_cause == "mid_page" and idx == len(pages)) else 0
                page_glyphs = emitted_line_glyphs + rejected_mid_page_glyph + p["unmapped_glyph_count"]
                min_glyphs += page_glyphs
                min_ops += p["image_count"] + (2 if page_glyphs > 0 else 0)

            if "uncertain_reading_order" in reasons:
                min_glyphs = max(min_glyphs, 1)
                min_ops = max(min_ops, 2)
            require(
                min_glyphs <= budgets["max_positioned_glyphs"],
                f"{stem}: observed glyph lower bound ({min_glyphs}) > budgets.max_positioned_glyphs ({budgets['max_positioned_glyphs']})",
            )
            require(
                min_ops <= budgets["max_content_operators"],
                f"{stem}: observed content-operator lower bound ({min_ops}) > budgets.max_content_operators ({budgets['max_content_operators']})",
            )
            if resolved_cause == "mid_page":
                rem_glyphs = budgets["max_positioned_glyphs"] - admitted_and_unmapped_glyphs
                max_pdf_line_bytes = 129 * rem_glyphs - 1
                _check_mid_page_truncation_feasibility(
                    stem,
                    emitted_blocks=block_count,
                    emitted_leaves=len(leaves),
                    emitted_bytes=output_bytes,
                    new_container=1 if pages[-1]["line_count"] == 0 else 0,
                    max_cand_leaf_bytes=max_pdf_line_bytes,
                    budgets=budgets,
                )
        else:
            # PPTX OOXML structural lower bounds (UTF-8/UTF-16 safe, counting <p:pic> markup and rejected candidate paragraph)
            require(input_bytes >= 22, f"{stem}: valid PPTX ZIP requires input_bytes >= 22, got {input_bytes}")
            distinct_slides = {str(b["loc"]["part"]) for b in doc["blocks"]}  # type: ignore[union-attr, index]
            # Slide entries are only resolved/opened when their walk begins (§5.2 bullet 1, §5.6);
            # a 0-page stop at max_pages=0 only reads [Content_Types].xml, presentation.xml, and presentation.xml.rels.
            min_entries = 3 + max(len(distinct_slides), 1 if len(pages) >= 1 else 0)
            has_any_pic = any(p["image_count"] > 0 for p in pages)
            min_depth = 5 if total_cand_leaves >= 1 else (4 if has_any_pic else (3 if expected_total >= 1 else 2))

            leaves_by_slide: dict[int, list[dict[str, object]]] = {idx: [] for idx in range(1, len(pages) + 1)}
            for lf in leaves:
                s_idx = int(lf["loc"]["slide"])  # type: ignore[index]
                leaves_by_slide[s_idx].append(lf)

            slide_stream_mins: list[int] = []
            for idx, p in enumerate(pages, start=1):
                s_cands = len(leaves_by_slide[idx])
                s_text_min = sum(min_xml_encoded_bytes(str(lf["text"])) for lf in leaves_by_slide[idx])
                if resolved_cause == "mid_page" and idx == len(pages):
                    s_cands += 1
                    s_text_min += 1
                # Each <p:pic> requires >= 6 XML bytes (<pic/>) and each <a:p><a:t>..</a:t></a:p> leaf >= 14 XML framing bytes
                slide_stream_mins.append(15 + 6 * p["image_count"] + 14 * s_cands + s_text_min)

            pptx_streams = [15, 15, 15] + slide_stream_mins
            require(
                budgets["max_archive_entries"] >= min_entries,
                f"{stem}: PPTX requires max_archive_entries >= {min_entries}, got {budgets['max_archive_entries']}",
            )
            require(
                budgets["max_object_depth"] >= min_depth,
                f"{stem}: PPTX requires max_object_depth >= {min_depth}, got {budgets['max_object_depth']}",
            )
            _check_ooxml_stream_and_ratio_bounds(
                stem,
                "pptx",
                stream_mins=pptx_streams,
                min_total_decoded=sum(pptx_streams),
                max_possible_streams=len(pptx_streams),
                input_bytes=input_bytes,
                budgets=budgets,
            )
            if resolved_cause == "mid_page":
                # Deduct all already-reserved stream, total, and archive-ratio bytes (`pptx_streams` already includes 15+14+1
                # for the rejected paragraph on the active last slide `pptx_streams[-1]`, plus all earlier slides and mandatory parts)!
                rem_last_slide_xml = _ooxml_residual_single_stream_bytes(
                    stream_mins=pptx_streams,
                    active_idx=len(pptx_streams) - 1,
                    input_bytes=input_bytes,
                    budgets=budgets,
                )
                max_pptx_cand_utf8 = 1 + (3 * rem_last_slide_xml) // 2
                _check_mid_page_truncation_feasibility(
                    stem,
                    emitted_blocks=block_count,
                    emitted_leaves=len(leaves),
                    emitted_bytes=output_bytes,
                    new_container=1 if pages[-1]["line_count"] == 0 else 0,
                    max_cand_leaf_bytes=max_pptx_cand_utf8,
                    budgets=budgets,
                )
    else:
        require(cov is None, f"{stem}: non-paginated bundle unexpected coverage")
        resolved_cause = "mid_page" if "limit_truncated" in reasons else "none"
        check_document_invariants(doc, fmt_kind, f"{stem}.document.json", cutoff_cause=resolved_cause)
        leaves = [b for b in doc["blocks"] if "children" not in b]  # type: ignore[union-attr]
        total_cand_leaves = len(leaves) + (1 if resolved_cause == "mid_page" else 0)
        sum_leaf_utf8 = sum(len(str(b["text"]).encode("utf-8")) for b in leaves)
        sum_leaf_xml_min = sum(min_xml_encoded_bytes(str(b["text"])) for b in leaves)

        if fmt_kind == "docx":
            require(input_bytes >= 22, f"{stem}: valid DOCX ZIP requires input_bytes >= 22, got {input_bytes}")
            # Even under default namespace + nested <txbxContent><p>, every flushed candidate leaf requires >= 10 XML tag bytes (<p><t>...</t></p>)
            min_doc_xml = (
                (15 + 10 * total_cand_leaves if total_cand_leaves >= 1 else 15)
                + sum_leaf_xml_min
                + (1 if resolved_cause == "mid_page" else 0)
            )
            min_depth = 4 if total_cand_leaves >= 1 else 2
            require(budgets["max_archive_entries"] >= 2, f"{stem}: DOCX requires max_archive_entries >= 2")
            require(budgets["max_object_depth"] >= min_depth, f"{stem}: DOCX requires max_object_depth >= {min_depth}")
            docx_streams = [15, min_doc_xml]
            _check_ooxml_stream_and_ratio_bounds(
                stem,
                "docx",
                stream_mins=docx_streams,
                min_total_decoded=sum(docx_streams),
                max_possible_streams=2,
                input_bytes=input_bytes,
                budgets=budgets,
            )
            if resolved_cause == "mid_page":
                # Deduct `min_doc_xml` (admitted text + framing + `[Content_Types].xml`) from stream, total, and ratio ceilings!
                rem_docx_xml = _ooxml_residual_single_stream_bytes(
                    stream_mins=docx_streams,
                    active_idx=1,
                    input_bytes=input_bytes,
                    budgets=budgets,
                )
                max_docx_cand_utf8 = 1 + (3 * rem_docx_xml) // 2
                _check_mid_page_truncation_feasibility(
                    stem,
                    emitted_blocks=block_count,
                    emitted_leaves=len(leaves),
                    emitted_bytes=output_bytes,
                    new_container=0,
                    max_cand_leaf_bytes=max_docx_cand_utf8,
                    budgets=budgets,
                )
        elif fmt_kind == "xlsx":
            require(input_bytes >= 22, f"{stem}: valid XLSX ZIP requires input_bytes >= 22, got {input_bytes}")
            sheet_order: list[str] = []
            sheet_stats: dict[str, list[int]] = {}
            sheet_lit_counts: dict[str, dict[str, int]] = {}
            lit_enc_bytes: dict[str, int] = {}
            for b in leaves:
                sp = str(b["loc"]["part"])  # type: ignore[index]
                if sp not in sheet_stats:
                    sheet_order.append(sp)
                    sheet_stats[sp] = [0, 0]  # [cand_rows, non_empty_cells]
                    sheet_lit_counts[sp] = {}
                sheet_stats[sp][0] += 1
                for c in b["cells"]:  # type: ignore[index]
                    cs = str(c)
                    if cs != "":
                        sheet_stats[sp][1] += 1
                        if cs not in ("TRUE", "FALSE"):
                            sheet_lit_counts[sp][cs] = sheet_lit_counts[sp].get(cs, 0) + 1
                            if cs not in lit_enc_bytes:
                                lit_enc_bytes[cs] = min_xml_encoded_bytes(cs)
            # Helper to build `sheet_min_by_part` and evaluate `_check_xlsx_literal_stream_packing` for a candidate sheet topology
            def eval_xlsx_topology(
                cand_on_new_sheet: bool,
            ) -> tuple[bool, str, int, int, list[int], int]:
                t_order = list(sheet_order)
                t_stats = {sp: list(sheet_stats[sp]) for sp in sheet_order}
                t_lits = {sp: dict(sheet_lit_counts[sp]) for sp in sheet_order}
                if resolved_cause == "mid_page":
                    if cand_on_new_sheet or not t_order:
                        t_order.append("__cand_sheet__")
                        t_stats["__cand_sheet__"] = [1, 1]
                        t_lits["__cand_sheet__"] = {}
                    else:
                        t_stats[t_order[-1]][0] += 1
                        t_stats[t_order[-1]][1] += 1

                t_min_sheets = len(t_order)
                t_min_entries = 3 + t_min_sheets
                if budgets["max_archive_entries"] < t_min_entries:
                    return False, f"{stem}: XLSX requires max_archive_entries >= {t_min_entries}, got {budgets['max_archive_entries']}", 0, 0, [], 0
                t_sheet_min_map = {sp: 15 + 11 * t_stats[sp][0] + 15 * t_stats[sp][1] for sp in t_order}
                t_sheet_mins = [t_sheet_min_map[sp] for sp in t_order]
                t_can_shared = budgets["max_archive_entries"] >= t_min_entries + 1
                t_max_streams = t_min_entries + (1 if t_can_shared else 0)
                try:
                    t_min_tot, t_max_row = _check_xlsx_literal_stream_packing(
                        stem,
                        sheet_order=t_order,
                        sheet_mins=t_sheet_min_map,
                        sheet_lit_counts=t_lits,
                        lit_enc_bytes=lit_enc_bytes,
                        can_use_shared=t_can_shared,
                        input_bytes=input_bytes,
                        budgets=budgets,
                        need_mid_page_overflow_from=need_xlsx_cand_utf8,
                    )
                    return True, "", t_min_tot, t_max_row, t_sheet_mins, t_max_streams
                except ControlFailure as exc:
                    return False, str(exc), 0, 0, [], 0

            min_depth = 5 if total_cand_leaves >= 1 else 3
            require(
                budgets["max_object_depth"] >= min_depth,
                f"{stem}: XLSX requires max_object_depth >= {min_depth}, got {budgets['max_object_depth']}",
            )
            lit_mins = list(lit_enc_bytes.values())
            max_lit_stream = max((m + 7 for m in lit_mins), default=15)

            need_xlsx_cand_utf8: int | None = None
            if resolved_cause == "mid_page":
                sep_b = 0 if len(leaves) == 0 else 1
                if (block_count + 1) <= budgets["max_blocks"]:
                    need_xlsx_cand_utf8 = (budgets["max_output_bytes"] - output_bytes - sep_b) + 1
                    require(
                        need_xlsx_cand_utf8 >= 1,
                        f"{stem}: invalid mid-page XLSX output_bytes ({output_bytes}) > max_output_bytes ({budgets['max_output_bytes']})",
                    )

            # Evaluate same-worksheet placement first; when `resolved_cause == "mid_page"` and `sheet_order` is non-empty,
            # ALSO allow the rejected row to be the first row of a newly opened subsequent worksheet (`sheet{K+1}.xml`, charging
            # +1 archive entry and +41 fresh worksheet framing bytes)!
            ok_same, err_same, min_total_decoded, max_xlsx_row_bytes, chosen_sheet_mins, max_possible_xlsx_streams = eval_xlsx_topology(False)
            if resolved_cause == "mid_page" and sheet_order:
                ok_next, _, tot_next, row_next, mins_next, streams_next = eval_xlsx_topology(True)
                if not ok_same and ok_next:
                    ok_same = True
                    min_total_decoded = tot_next
                    max_xlsx_row_bytes = row_next
                    chosen_sheet_mins = mins_next
                    max_possible_xlsx_streams = streams_next
                elif ok_same and ok_next:
                    if row_next > max_xlsx_row_bytes:
                        max_xlsx_row_bytes = row_next
                    if tot_next < min_total_decoded:
                        min_total_decoded = tot_next
                        chosen_sheet_mins = mins_next
                        max_possible_xlsx_streams = streams_next
            if not ok_same:
                raise ControlFailure(err_same)

            xlsx_streams = [15, 15, 15] + chosen_sheet_mins
            _check_ooxml_stream_and_ratio_bounds(
                stem,
                "xlsx",
                stream_mins=xlsx_streams + ([max_lit_stream] if max_lit_stream > max(xlsx_streams) else []),
                min_total_decoded=min_total_decoded,
                max_possible_streams=max_possible_xlsx_streams,
                input_bytes=input_bytes,
                budgets=budgets,
            )
            if resolved_cause == "mid_page":
                _check_mid_page_truncation_feasibility(
                    stem,
                    emitted_blocks=block_count,
                    emitted_leaves=len(leaves),
                    emitted_bytes=output_bytes,
                    new_container=0,
                    max_cand_leaf_bytes=max(1, max_xlsx_row_bytes),
                    budgets=budgets,
                )
        elif fmt_kind == "xml":
            if resolved_cause == "none":
                k_xml = len(leaves)
                min_xml_depth = 2 if k_xml >= 2 else 1
                require(
                    budgets["max_object_depth"] >= min_xml_depth,
                    f"{stem}: XML with {total_cand_leaves} candidate leaves requires max_object_depth >= {min_xml_depth}",
                )
                # Alternating root/child text (<r>L1<b>L2</b>L3...</r>) requires >= 7 bytes for root + 7 per child pair (+4 if even k >= 2)
                min_tag_bytes = 4 if k_xml == 0 else (7 * ((k_xml + 1) // 2) + (4 if k_xml % 2 == 0 else 0))
                min_req_input = min_tag_bytes + sum_leaf_utf8
                require(
                    input_bytes >= min_req_input,
                    f"{stem}: XML requires input_bytes >= {min_req_input}, got {input_bytes}",
                )
            else:
                # Jointly condition streaming XML prefix tag consumption and remaining candidate capacity on max_object_depth!
                k_xml = len(leaves) + 1
                min_prefix_tags = _min_streaming_xml_prefix_tags(k_xml, budgets["max_object_depth"])
                require(
                    min_prefix_tags is not None,
                    f"{stem}: XML with {k_xml} candidate leaves is impossible at max_object_depth={budgets['max_object_depth']}",
                )
                assert min_prefix_tags is not None
                min_req_input = min_prefix_tags + sum_leaf_utf8 + 1
                require(
                    input_bytes >= min_req_input,
                    f"{stem}: streaming-truncated XML at max_object_depth={budgets['max_object_depth']} requires input_bytes >= {min_req_input}, got {input_bytes}",
                )
                rem_xml_bytes = input_bytes - min_prefix_tags - sum_leaf_utf8
                _check_mid_page_truncation_feasibility(
                    stem,
                    emitted_blocks=block_count,
                    emitted_leaves=len(leaves),
                    emitted_bytes=output_bytes,
                    new_container=0,
                    max_cand_leaf_bytes=rem_xml_bytes,
                    budgets=budgets,
                )
        elif fmt_kind == "html":
            # Every HTML document constructs implicit `<html>` (1) -> `<head>` (2) + `<body>` (2),
            # and any HTML document with >= 1 B_html candidate leaf reaches depth >= 3!
            min_html_depth = 3 if total_cand_leaves >= 1 else 2
            require(
                budgets["max_object_depth"] >= min_html_depth,
                f"{stem}: HTML bundle requires max_object_depth >= {min_html_depth}, got {budgets['max_object_depth']}",
            )
            html_first_tag_cost = {
                "html:paragraph": 3,   # <p>
                "html:heading": 4,     # <h1>..<h6>
                "html:list_item": 4,   # <li>
                "html:code": 5,        # <pre>
                "html:blockquote": 12, # <blockquote>
            }
            if total_cand_leaves >= 1:
                seen_html_kinds = {str(lf["kind"]) for lf in leaves}
                min_html_syntax = sum(html_first_tag_cost[k] for k in seen_html_kinds) + 3 * (total_cand_leaves - len(seen_html_kinds))
                min_emitted_raw = sum(
                    sum(1 if (ch == "\ufffd" or ord(ch) < 128) else 2 for ch in str(lf["text"]))
                    for lf in leaves
                )
                min_html_input = min_html_syntax + min_emitted_raw + (1 if resolved_cause == "mid_page" else 0)
                require(
                    input_bytes >= min_html_input,
                    f"{stem}: html requires input_bytes >= {min_html_input} (syntax={min_html_syntax} + content) across {total_cand_leaves} candidate leaves, got {input_bytes}",
                )
                if resolved_cause == "mid_page":
                    rem_html_raw = input_bytes - min_html_syntax - min_emitted_raw
                    _check_mid_page_truncation_feasibility(
                        stem,
                        emitted_blocks=block_count,
                        emitted_leaves=len(leaves),
                        emitted_bytes=output_bytes,
                        new_container=0,
                        max_cand_leaf_bytes=3 * rem_html_raw,
                        budgets=budgets,
                    )
        elif fmt_kind == "markdown":
            md_kind_syntax = {
                "markdown:paragraph": 0,
                "markdown:code": 1,      # "\t..." indented code block
                "markdown:heading": 2,   # "# ..." or "...\n="
                "markdown:list_item": 2, # "- ..." / "* ..." / "+ ..."
            }
            if total_cand_leaves >= 1:
                min_md_syntax = sum(md_kind_syntax[str(lf["kind"])] for lf in leaves) + max(0, total_cand_leaves - 1)
                min_md_emitted_raw = 0
                for lf in leaves:
                    ltxt = str(lf["text"])
                    n_sp = ltxt.count(" ")
                    n_ff = ltxt.count("\ufffd")
                    n_oa = sum(1 for ch in ltxt if ord(ch) < 128 and ch != " ")
                    n_on = len(ltxt) - n_sp - n_ff - n_oa
                    min_md_emitted_raw += max(1, (n_sp + 3) // 4 + n_ff + n_oa + 2 * n_on)
                min_md_input = min_md_syntax + min_md_emitted_raw + (1 if resolved_cause == "mid_page" else 0)
                require(
                    input_bytes >= min_md_input,
                    f"{stem}: markdown requires input_bytes >= {min_md_input} (syntax={min_md_syntax} + content) across {total_cand_leaves} candidate leaves, got {input_bytes}",
                )
                if resolved_cause == "mid_page":
                    rem_md_raw = input_bytes - min_md_syntax - min_md_emitted_raw
                    _check_mid_page_truncation_feasibility(
                        stem,
                        emitted_blocks=block_count,
                        emitted_leaves=len(leaves),
                        emitted_bytes=output_bytes,
                        new_container=0,
                        max_cand_leaf_bytes=4 * rem_md_raw,
                        budgets=budgets,
                    )


PDF_UNINSPECTED_ONLY_CODES = frozenset(
    {
        "max_input_bytes",
        "format_disabled",
        "format_not_implemented_in_tree",
        "invalid_pdf_header",
        "max_recovery_scan_bytes",
        "invalid_pdf_xref",
    }
)
PDF_DUAL_PHASE_CODES = frozenset(
    {
        "max_objects",
        "max_object_depth",
        "cyclic_object_graph",
        "max_filter_chain_length",
        "max_decoded_stream_bytes",
        "max_total_decoded_bytes",
        "max_decompression_ratio",
        "unsupported_pdf_filter",
        "invalid_pdf_stream",
        "invalid_pdf_object",
    }
)
PDF_PHASE5_ONLY_CODES = frozenset(
    {
        "max_pages",
        "max_blocks",
        "max_output_bytes",
        "max_xobject_depth",
        "max_content_operators",
        "max_positioned_glyphs",
        "unsupported_pdf_writing_mode",
        "invalid_cmap",
        "coordinate_overflow",
    }
)
OOXML_UNINSPECTED_ONLY_CODES = frozenset(
    {
        "max_input_bytes",
        "format_disabled",
        "format_not_implemented_in_tree",
    }
)
OOXML_UNENCRYPTED_ONLY_CODES = frozenset(
    {
        "max_archive_entries",
        "missing_required_part",
        "invalid_ooxml_part_name",
        "max_decoded_stream_bytes",
        "max_total_decoded_bytes",
        "max_decompression_ratio",
        "max_object_depth",
        "invalid_xml",
        "max_blocks",
        "max_output_bytes",
    }
)
TEXT_UNINSPECTED_ONLY_CODES = frozenset(
    {
        "max_input_bytes",
        "format_disabled",
        "format_not_implemented_in_tree",
        "invalid_utf8",
    }
)
TEXT_UNENCRYPTED_ONLY_CODES = frozenset(
    {
        "max_object_depth",
        "max_blocks",
        "max_output_bytes",
    }
)


def _require_authenticated_pdf_posture(stem: str, posture: dict[str, object]) -> None:
    require(
        posture.get("state") == "encrypted"
        and posture.get("handler") == "standard"
        and posture.get("revision") in (2, 3, 4, 5, 6)
        and posture.get("empty_user_password") is True
        and is_exact_int(posture.get("permissions_mask")),
        f"{stem}: post-auth encrypted PDF receipt requires standard R2-R6, empty_user_password=true, and permissions_mask: {posture}",
    )


def check_refused_bundle_semantics(stem: str, rec: dict[str, object], lim_obj: dict[str, object]) -> None:
    budgets: dict[str, int] = lim_obj["budgets"]  # type: ignore[assignment]
    refusal: dict[str, object] = rec["refusal"]  # type: ignore[assignment]
    kind = str(refusal["kind"])
    code = str(refusal["code"])
    input_bytes = int(rec["input_bytes"])  # type: ignore[arg-type]

    # Mandatory Phase-1 input-envelope precedence across EVERY refusal kind!
    if kind == "limit_exceeded" and code == "max_input_bytes":
        require(
            input_bytes > budgets["max_input_bytes"],
            f"{stem}: max_input_bytes refusal requires input_bytes ({input_bytes}) > budget ({budgets['max_input_bytes']})",
        )
    else:
        require(
            input_bytes <= budgets["max_input_bytes"],
            f"{stem}: refusal ({kind}:{code}) violates Phase-1 max_input_bytes precedence ({input_bytes} > {budgets['max_input_bytes']})",
        )

    # Complete (format.family/kind, refusal.code, security_posture.state, handler) matrix
    posture: dict[str, object] = rec["security_posture"]  # type: ignore[assignment]
    state = str(posture["state"])
    fmt: dict[str, object] = rec["format"]  # type: ignore[assignment]
    fmt_family = str(fmt["family"])
    fmt_kind = str(fmt["kind"])
    check_engine_tree_format_dispatch(stem, rec, fmt_kind=fmt_kind, outcome="refused", refusal_code=code)

    if fmt_family == "unknown":
        require(
            code in ("max_input_bytes", "unknown_format") and state == "uninspected" and set(posture.keys()) == {"state"},
            f"{stem}: unknown format refusal must be max_input_bytes/unknown_format with uninspected posture",
        )
    elif fmt_family == "text":
        if code in TEXT_UNINSPECTED_ONLY_CODES:
            require(state == "uninspected" and set(posture.keys()) == {"state"}, f"{stem}: text {code!r} requires uninspected")
        elif code in TEXT_UNENCRYPTED_ONLY_CODES or (fmt_kind == "xml" and code == "invalid_xml"):
            require(state == "unencrypted" and set(posture.keys()) == {"state"}, f"{stem}: text {code!r} requires unencrypted")
        else:
            raise ControlFailure(f"{stem}: refusal code {code!r} forbidden for text format {fmt_kind!r}")
    elif fmt_family == "ooxml":
        if code in OOXML_UNINSPECTED_ONLY_CODES:
            require(state == "uninspected" and set(posture.keys()) == {"state"}, f"{stem}: ooxml {code!r} requires uninspected")
        elif code == "encrypted_archive":
            require(
                state == "encrypted"
                and posture.get("handler") in ("ooxml-cfb", "zip-crypto")
                and set(posture.keys()) == {"state", "handler"},
                f"{stem}: ooxml encrypted_archive requires ooxml-cfb or zip-crypto handler without PDF fields: {posture}",
            )
        elif code == "invalid_zip":
            require(
                state in ("uninspected", "unencrypted") and set(posture.keys()) == {"state"},
                f"{stem}: ooxml invalid_zip requires uninspected or unencrypted posture",
            )
        elif code in OOXML_UNENCRYPTED_ONLY_CODES or (fmt_kind == "pptx" and code == "max_pages"):
            require(state == "unencrypted" and set(posture.keys()) == {"state"}, f"{stem}: ooxml {code!r} requires unencrypted")
        else:
            raise ControlFailure(f"{stem}: refusal code {code!r} forbidden for ooxml format {fmt_kind!r}")
    elif fmt_family == "pdf":
        if code in PDF_UNINSPECTED_ONLY_CODES:
            require(state == "uninspected" and set(posture.keys()) == {"state"}, f"{stem}: pdf {code!r} requires uninspected")
        elif code == "unsupported_security_handler":
            require(
                state == "encrypted"
                and isinstance(posture.get("handler"), str)
                and posture["handler"] not in ("standard", "ooxml-cfb", "zip-crypto")
                and set(posture.keys()) == {"state", "handler"},
                f"{stem}: pdf unsupported_security_handler requires non-standard/non-ooxml handler: {posture}",
            )
        elif code == "unsupported_encryption_revision":
            require(
                state == "encrypted"
                and posture.get("handler") == "standard"
                and posture.get("empty_user_password", False) is False,
                f"{stem}: pdf unsupported_encryption_revision requires handler='standard' and empty_user_password!=true",
            )
        elif code == "password_required":
            rev_ok = "revision" not in posture or posture["revision"] in (2, 3, 4, 5, 6)
            require(
                state == "encrypted"
                and posture.get("handler") == "standard"
                and rev_ok
                and posture.get("empty_user_password", False) is False,
                f"{stem}: pdf password_required requires handler='standard', revision in 2..6, and empty_user_password!=true",
            )
        elif code in PDF_DUAL_PHASE_CODES:
            if state in ("uninspected", "unencrypted"):
                require(set(posture.keys()) == {"state"}, f"{stem}: extra posture fields on {state}")
            else:
                _require_authenticated_pdf_posture(stem, posture)
        elif code in PDF_PHASE5_ONLY_CODES:
            if state == "unencrypted":
                require(set(posture.keys()) == {"state"}, f"{stem}: extra posture fields on unencrypted")
            elif state == "encrypted":
                _require_authenticated_pdf_posture(stem, posture)
            else:
                raise ControlFailure(f"{stem}: pdf Phase-5 refusal {code!r} forbids state='uninspected'")
        else:
            raise ControlFailure(f"{stem}: refusal code {code!r} forbidden for pdf format")
    else:
        raise ControlFailure(f"{stem}: unknown format family {fmt_family!r}")

    if kind == "limit_exceeded":
        expected_budget = budgets[code]
        require(
            refusal["budget"] == expected_budget,
            f"{stem}: refusal.budget {refusal['budget']} != limits.budgets[{code}] ({expected_budget})",
        )
        if code in ("max_pages", "max_blocks", "max_output_bytes"):
            require(
                lim_obj["output_overflow"] == "refuse",
                f"{stem}: output limit refusal requires output_overflow='refuse', got {lim_obj['output_overflow']!r}",
            )

    # Length-provable Phase-3 framing, earlier-phase budget prerequisites & cross-budget precedence constraints (§5.1, §5.4, §5.6)
    if code not in ("max_input_bytes", "format_disabled", "format_not_implemented_in_tree", "unknown_format"):
        is_paginated_fmt = fmt_kind in ("pdf", "pptx")
        if code in ("max_blocks", "max_output_bytes"):
            if is_paginated_fmt:
                require(
                    budgets["max_pages"] >= 1,
                    f"{stem}: {fmt_kind} {code!r} refusal impossible with max_pages=0 (page cap refuses first)",
                )
            if code == "max_output_bytes":
                min_req_blocks = 2 if is_paginated_fmt else 1
                require(
                    budgets["max_blocks"] >= min_req_blocks,
                    f"{stem}: {fmt_kind} max_output_bytes refusal requires max_blocks >= {min_req_blocks} (max_blocks refuses first), got {budgets['max_blocks']}",
                )
            else:
                b_cap = budgets["max_blocks"]
                min_adm_leaves = max(0, b_cap - budgets["max_pages"], b_cap // 2) if is_paginated_fmt else b_cap
                min_req_out = 0 if min_adm_leaves == 0 else (2 * min_adm_leaves - 1)
                require(
                    budgets["max_output_bytes"] >= min_req_out,
                    f"{stem}: {fmt_kind} max_blocks={b_cap} refusal requires admitting >= {min_adm_leaves} prior leaves ({min_req_out} UTF-8 bytes), impossible with max_output_bytes={budgets['max_output_bytes']}",
                )

        if fmt_family in ("pdf", "ooxml") and code == "max_decoded_stream_bytes":
            require(
                budgets["max_decoded_stream_bytes"] <= budgets["max_total_decoded_bytes"],
                f"{stem}: {fmt_kind} max_decoded_stream_bytes ({budgets['max_decoded_stream_bytes']}) > max_total_decoded_bytes ({budgets['max_total_decoded_bytes']}); total cap fires first (§5.4)",
            )

        if code == "invalid_utf8":
            require(input_bytes >= 1, f"{stem}: invalid_utf8 refusal impossible on 0-byte input")
        elif fmt_family == "pdf":
            if code != "invalid_pdf_header":
                require(
                    input_bytes >= 8,
                    f"{stem}: pdf refusal {code!r} impossible with input_bytes={input_bytes} (< 8 bytes fails invalid_pdf_header)",
                )
                if code == "max_recovery_scan_bytes":
                    require(
                        input_bytes > budgets["max_recovery_scan_bytes"],
                        f"{stem}: pdf max_recovery_scan_bytes refusal requires input_bytes ({input_bytes}) > budget ({budgets['max_recovery_scan_bytes']})",
                    )
                if code in PDF_PHASE5_ONLY_CODES:
                    min_pdf_objs = (3 + budgets["max_pages"]) if code == "max_pages" else 3
                    require(
                        budgets["max_objects"] >= min_pdf_objs,
                        f"{stem}: pdf Phase-5 refusal {code!r} requires max_objects >= {min_pdf_objs} (Catalog + Pages + Page), got {budgets['max_objects']}",
                    )
                    require(
                        budgets["max_object_depth"] >= 2,
                        f"{stem}: pdf Phase-5 refusal {code!r} requires max_object_depth >= 2, got {budgets['max_object_depth']}",
                    )
                    if code != "max_pages":
                        require(
                            budgets["max_pages"] >= 1,
                            f"{stem}: pdf intra-page refusal {code!r} impossible with max_pages=0 (max_pages refuses before opening page 1)",
                        )
                    if code in ("max_blocks", "max_output_bytes"):
                        require(
                            budgets["max_content_operators"] >= 2,
                            f"{stem}: pdf {code!r} refusal requires max_content_operators >= 2, got {budgets['max_content_operators']}",
                        )
                        if code == "max_blocks":
                            eff_pdf_pages = min(
                                budgets["max_pages"],
                                budgets["max_objects"] - 2,
                                budgets["max_content_operators"] // 2,
                                budgets["max_positioned_glyphs"],
                            )
                            b_cap_pdf = budgets["max_blocks"]
                            min_adm_pdf = max(0, b_cap_pdf - eff_pdf_pages, b_cap_pdf // 2)
                            min_req_out_pdf = 0 if min_adm_pdf == 0 else (2 * min_adm_pdf - 1)
                            require(
                                budgets["max_output_bytes"] >= min_req_out_pdf,
                                f"{stem}: pdf max_blocks={b_cap_pdf} refusal with <= {eff_pdf_pages} feasible text pages requires max_output_bytes >= {min_req_out_pdf}, got {budgets['max_output_bytes']}",
                            )
                            min_g = min_adm_pdf + 1
                            require(
                                budgets["max_positioned_glyphs"] >= min_g,
                                f"{stem}: pdf max_blocks={b_cap_pdf} refusal with <= {eff_pdf_pages} feasible text pages requires max_positioned_glyphs >= {min_g}, got {budgets['max_positioned_glyphs']}",
                            )
                        else:
                            require(
                                129 * budgets["max_positioned_glyphs"] - 1 > budgets["max_output_bytes"],
                                f"{stem}: pdf max_output_bytes={budgets['max_output_bytes']} impossible with max_positioned_glyphs={budgets['max_positioned_glyphs']}",
                            )
        elif fmt_family == "ooxml":
            if code == "encrypted_archive":
                min_enc = 8 if posture.get("handler") == "ooxml-cfb" else 98
                require(input_bytes >= min_enc, f"{stem}: ooxml encrypted_archive ({posture.get('handler')}) requires input_bytes >= {min_enc}, got {input_bytes}")
            elif code != "invalid_zip":
                min_zip = 22 if code == "missing_required_part" else (
                    22 + 46 * (budgets["max_archive_entries"] + 1) if code == "max_archive_entries" else 98
                )
                require(input_bytes >= min_zip, f"{stem}: ooxml refusal {code!r} requires input_bytes >= {min_zip}, got {input_bytes}")
                if code not in ("missing_required_part", "max_archive_entries"):
                    if fmt_kind == "docx":
                        min_req_entries = 2
                    elif fmt_kind == "xlsx":
                        min_req_entries = 4 if code in ("max_blocks", "max_output_bytes") else 3
                    else:
                        if code in ("max_blocks", "max_output_bytes"):
                            min_req_entries = 4
                        elif code == "max_pages":
                            # Slide 1 is only resolved/opened when budgets['max_pages'] >= 1 (§5.2, §5.6)
                            min_req_entries = 3 if budgets["max_pages"] == 0 else 4
                        else:
                            min_req_entries = 3
                    require(
                        budgets["max_archive_entries"] >= min_req_entries,
                        f"{stem}: {fmt_kind} refusal {code!r} requires max_archive_entries >= {min_req_entries}, got {budgets['max_archive_entries']}",
                    )
                    if fmt_kind == "pptx" and code == "max_pages":
                        require(
                            budgets["max_object_depth"] >= 3,
                            f"{stem}: pptx max_pages refusal requires max_object_depth >= 3, got {budgets['max_object_depth']}",
                        )
                        walked_slides_mp = budgets["max_pages"]
                        mp_streams = [15, 15, 15] + ([15] if walked_slides_mp >= 1 else [])
                        _check_ooxml_stream_and_ratio_bounds(
                            stem,
                            "pptx",
                            stream_mins=mp_streams,
                            min_total_decoded=45 + 15 * walked_slides_mp,
                            max_possible_streams=3 + walked_slides_mp,
                            input_bytes=input_bytes,
                            budgets=budgets,
                        )
                    elif code in ("max_blocks", "max_output_bytes"):
                        min_ooxml_d = 4 if fmt_kind == "docx" else 5
                        require(
                            budgets["max_object_depth"] >= min_ooxml_d,
                            f"{stem}: {fmt_kind} {code!r} refusal requires max_object_depth >= {min_ooxml_d}, got {budgets['max_object_depth']}",
                        )
                        if fmt_kind == "docx":
                            k_cand = (budgets["max_blocks"] + 1) if code == "max_blocks" else 1
                            min_xml_pay = k_cand if code == "max_blocks" else (2 * (budgets["max_output_bytes"] + 1) + 2) // 3
                            d_streams = [15, 15 + 10 * k_cand + min_xml_pay]
                            _check_ooxml_stream_and_ratio_bounds(
                                stem,
                                "docx",
                                stream_mins=d_streams,
                                min_total_decoded=sum(d_streams),
                                max_possible_streams=2,
                                input_bytes=input_bytes,
                                budgets=budgets,
                            )
                        elif fmt_kind == "xlsx":
                            if code == "max_blocks":
                                k_rows = budgets["max_blocks"] + 1
                                compressed_avail_x = max(0, input_bytes - 22)
                                grace_x = budgets["decompression_ratio_grace_bytes"]
                                ratio_x = budgets["max_decompression_ratio"]
                                ratio_cap_x = compressed_avail_x * ratio_x
                                eff_single_cap_x = min(
                                    budgets["max_decoded_stream_bytes"],
                                    max(grace_x, ratio_cap_x),
                                )
                                require(
                                    budgets["max_decoded_stream_bytes"] >= 41,
                                    f"{stem}: xlsx requires max_decoded_stream_bytes >= 41, got {budgets['max_decoded_stream_bytes']}",
                                )
                                max_rows_single_x = max(0, (eff_single_cap_x - 15) // 26)
                                require(
                                    max_rows_single_x >= 1,
                                    f"{stem}: xlsx required stream bytes (41) exceed decompression-ratio/grace ceiling ({max(grace_x, ratio_cap_x)})",
                                )
                                s_min_x = (k_rows + max_rows_single_x - 1) // max_rows_single_x
                                require(
                                    budgets["max_archive_entries"] >= 3 + s_min_x,
                                    f"{stem}: xlsx max_blocks={budgets['max_blocks']} requires max_archive_entries >= {3 + s_min_x}, got {budgets['max_archive_entries']}",
                                )
                                min_tot_at_smin = 45 + 15 * s_min_x + 26 * k_rows
                                require(
                                    budgets["max_total_decoded_bytes"] >= min_tot_at_smin,
                                    f"{stem}: xlsx requires max_total_decoded_bytes >= {min_tot_at_smin}, got {budgets['max_total_decoded_bytes']}",
                                )
                                s_max_x = min(
                                    k_rows,
                                    budgets["max_archive_entries"] - 3,
                                    (budgets["max_total_decoded_bytes"] - 45 - 26 * k_rows) // 15,
                                )
                                if eff_single_cap_x > grace_x:
                                    if grace_x < 41:
                                        mand_og_x = 45 if 15 > grace_x else 0
                                        min_og_x = mand_og_x + 15 * s_min_x + 26 * k_rows
                                    else:
                                        rows_grace_x = (grace_x - 15) // 26
                                        if max_rows_single_x <= rows_grace_x or k_rows <= s_max_x * rows_grace_x:
                                            min_og_x = 0
                                        else:
                                            excess_x = k_rows - s_max_x * rows_grace_x
                                            cap_above_x = max_rows_single_x - rows_grace_x
                                            h_over_x = (excess_x + cap_above_x - 1) // cap_above_x
                                            min_og_x = h_over_x * (15 + 26 * rows_grace_x) + 26 * excess_x
                                    if min_og_x > 0:
                                        require(
                                            min_og_x <= ratio_cap_x,
                                            f"{stem}: xlsx over-grace decoded streams ({min_og_x}) exceed archive compressed ratio capacity ({ratio_cap_x})",
                                        )
                            else:
                                x_streams = [15, 15, 15, 41]
                                _check_ooxml_stream_and_ratio_bounds(
                                    stem,
                                    "xlsx",
                                    stream_mins=x_streams,
                                    min_total_decoded=sum(x_streams),
                                    max_possible_streams=budgets["max_archive_entries"],
                                    input_bytes=input_bytes,
                                    budgets=budgets,
                                )
                        else:
                            if code == "max_blocks":
                                b_cap_p = budgets["max_blocks"]
                                eff_pptx_slides = min(
                                    budgets["max_pages"],
                                    max(0, (budgets["max_total_decoded_bytes"] - 45) // 30),
                                )
                                require(
                                    eff_pptx_slides >= 1,
                                    f"{stem}: pptx requires max_total_decoded_bytes >= 75, got {budgets['max_total_decoded_bytes']}",
                                )
                                max_leaves_per_sl = max(0, (budgets["max_decoded_stream_bytes"] - 15) // 15)
                                require(
                                    max_leaves_per_sl >= 1,
                                    f"{stem}: pptx requires max_decoded_stream_bytes >= 30, got {budgets['max_decoded_stream_bytes']}",
                                )
                                max_adm_by_out = (budgets["max_output_bytes"] + 1) // 2
                                c_lo1 = max(1, b_cap_p - max_adm_by_out)
                                c_lo2 = (b_cap_p + 1 + max_leaves_per_sl - 1) // (1 + max_leaves_per_sl)
                                # Note: on the rejecting slide C, the rejected leaf pushes blocks to >= b_cap_p + 1,
                                # and across C slides at most C * max_leaves_per_sl leaves + C containers exist:
                                c_lo2 = (b_cap_p + 1 + max_leaves_per_sl) // (1 + max_leaves_per_sl)
                                c_lo = max(c_lo1, c_lo2)
                                c_hi = min(eff_pptx_slides, max_adm_by_out + 1)
                                require(
                                    c_lo <= c_hi,
                                    f"{stem}: pptx max_blocks={b_cap_p} refusal infeasible under joint page/stream/total/output budgets",
                                )
                                c_best = min(c_hi, max(c_lo, (b_cap_p + 1) // 2))
                                min_adm_p = max(0, b_cap_p - c_best, c_best - 1)
                                min_cand_p = min_adm_p + 1
                                p_max_sl_stream = 15 + 15 * ((min_cand_p + c_best - 1) // c_best)
                                _check_ooxml_stream_and_ratio_bounds(
                                    stem,
                                    "pptx",
                                    stream_mins=[15, 15, 15, p_max_sl_stream],
                                    min_total_decoded=45 + 15 * c_best + 15 * min_cand_p,
                                    max_possible_streams=3 + c_best,
                                    input_bytes=input_bytes,
                                    budgets=budgets,
                                )
                            else:
                                p_streams = [15, 15, 15, 30]
                                _check_ooxml_stream_and_ratio_bounds(
                                    stem,
                                    "pptx",
                                    stream_mins=p_streams,
                                    min_total_decoded=sum(p_streams),
                                    max_possible_streams=4,
                                    input_bytes=input_bytes,
                                    budgets=budgets,
                                )
        elif fmt_family == "text":
            if fmt_kind == "xml":
                if code == "max_object_depth":
                    min_xml_r = 3 * (budgets["max_object_depth"] + 1)
                    require(input_bytes >= min_xml_r, f"{stem}: xml max_object_depth={budgets['max_object_depth']} refusal requires input_bytes >= {min_xml_r}, got {input_bytes}")
                elif code == "max_blocks":
                    k_xml_r = budgets["max_blocks"] + 1
                    min_xml_d_req = 2 if k_xml_r >= 2 else 1
                    require(
                        budgets["max_object_depth"] >= min_xml_d_req,
                        f"{stem}: xml max_blocks={budgets['max_blocks']} refusal requires max_object_depth >= {min_xml_d_req}, got {budgets['max_object_depth']}",
                    )
                    min_xml_p_tags = _min_streaming_xml_prefix_tags(k_xml_r, budgets["max_object_depth"])
                    require(min_xml_p_tags is not None, f"{stem}: impossible xml max_blocks={budgets['max_blocks']} at max_object_depth={budgets['max_object_depth']}")
                    assert min_xml_p_tags is not None
                    min_xml_b = min_xml_p_tags + k_xml_r
                    require(input_bytes >= min_xml_b, f"{stem}: xml max_blocks={budgets['max_blocks']} refusal requires input_bytes >= {min_xml_b}, got {input_bytes}")
                elif code == "max_output_bytes":
                    min_xml_o = 6 + (budgets["max_output_bytes"] + 1)
                    require(input_bytes >= min_xml_o, f"{stem}: xml max_output_bytes={budgets['max_output_bytes']} refusal requires input_bytes >= {min_xml_o}, got {input_bytes}")
            elif fmt_kind == "html":
                if code == "max_object_depth":
                    d_bud = budgets["max_object_depth"]
                    if d_bud <= 1:
                        min_html_d = 0
                    else:
                        delta_d = d_bud - 1
                        min_html_d = 11 * (delta_d // 4) + 3 * (delta_d % 4)
                    require(input_bytes >= min_html_d, f"{stem}: html max_object_depth={d_bud} refusal requires input_bytes >= {min_html_d}, got {input_bytes}")
                elif code in ("max_blocks", "max_output_bytes"):
                    require(
                        budgets["max_object_depth"] >= 3,
                        f"{stem}: html {code!r} refusal requires max_object_depth >= 3 (whole-tree depth check runs first), got {budgets['max_object_depth']}",
                    )
                    if code == "max_blocks":
                        min_html_b = 4 * (budgets["max_blocks"] + 1)
                        require(input_bytes >= min_html_b, f"{stem}: html max_blocks={budgets['max_blocks']} refusal requires input_bytes >= {min_html_b}, got {input_bytes}")
                    else:
                        min_html_o = 3 + ((budgets["max_output_bytes"] + 1) + 2) // 3
                        require(input_bytes >= min_html_o, f"{stem}: html max_output_bytes={budgets['max_output_bytes']} refusal requires input_bytes >= {min_html_o}, got {input_bytes}")
            elif fmt_kind == "markdown":
                if code == "max_object_depth":
                    min_md_d = budgets["max_object_depth"]
                    require(input_bytes >= min_md_d, f"{stem}: markdown max_object_depth={min_md_d} refusal requires input_bytes >= {min_md_d}, got {input_bytes}")
                elif code == "max_blocks":
                    min_md_b = 2 * budgets["max_blocks"] + 1
                    require(input_bytes >= min_md_b, f"{stem}: markdown max_blocks={budgets['max_blocks']} refusal requires input_bytes >= {min_md_b}, got {input_bytes}")
                elif code == "max_output_bytes":
                    m_bud = budgets["max_output_bytes"]
                    min_md_o = min(1 + (m_bud + 4) // 4, (m_bud + 3) // 3)
                    require(input_bytes >= min_md_o, f"{stem}: markdown max_output_bytes={m_bud} refusal requires input_bytes >= {min_md_o}, got {input_bytes}")


def check_bundle_directory_semantics(
    receipts_by_stem: dict[str, tuple[dict[str, object], str]],
    docs_by_stem: dict[str, tuple[dict[str, object], str]],
    covs_by_stem: dict[str, dict[str, object]],
    limits_by_id: dict[tuple[str, int], tuple[dict[str, object], str]],
) -> None:
    """Validate an entire bundle set in memory: ensures every document and coverage artifact belongs to an
    outcome=='ok' receipt (zero orphan document/coverage artifacts on refused or missing receipts) and every
    limits profile is referenced."""
    seen_doc_stems: set[str] = set()
    seen_cov_stems: set[str] = set()
    used_limits: set[tuple[str, int]] = set()

    for stem, (rec, rec_jcs_hex) in sorted(receipts_by_stem.items()):
        lp: dict[str, object] = rec["limits_profile"]  # type: ignore[assignment]
        key = (str(lp["profile_id"]), int(lp["revision"]))  # type: ignore[arg-type]
        require(key in limits_by_id, f"{stem}: unknown limits_profile {key}")
        used_limits.add(key)
        lim_obj, lim_jcs_sha = limits_by_id[key]
        require(
            lp["effective_limits_jcs_sha256"] == lim_jcs_sha,
            f"{stem}: effective_limits_jcs_sha256 mismatch ({lp['effective_limits_jcs_sha256']} != {lim_jcs_sha})",
        )

        if rec["outcome"] == "ok":
            require(stem in docs_by_stem, f"{stem}: missing paired document {stem}.document.json")
            seen_doc_stems.add(stem)
            doc, doc_jcs_sha = docs_by_stem[stem]
            require(rec["document_jcs_sha256"] == doc_jcs_sha, f"{stem}: document_jcs_sha256 mismatch")
            fmt_kind = str(rec["format"]["kind"])  # type: ignore[index]
            if fmt_kind in ("pdf", "pptx"):
                require(stem in covs_by_stem, f"{stem}: paginated ok bundle missing {stem}.coverage.json")
                seen_cov_stems.add(stem)
                cov = covs_by_stem[stem]
                expected_subject_uri = f"urn:docprims:receipt:{rec_jcs_hex}"
                check_ok_bundle_semantics(stem, rec, doc, lim_obj, cov=cov, expected_subject_uri=expected_subject_uri)
            else:
                require(stem not in covs_by_stem, f"{stem}: non-paginated bundle unexpected coverage artifact")
                check_ok_bundle_semantics(stem, rec, doc, lim_obj)
        else:
            require(
                stem not in docs_by_stem,
                f"{stem}: refused bundle must not have orphan {stem}.document.json",
            )
            require(
                stem not in covs_by_stem,
                f"{stem}: refused bundle must not have orphan {stem}.coverage.json",
            )
            check_refused_bundle_semantics(stem, rec, lim_obj)

    orphan_docs = sorted(set(docs_by_stem.keys()) - seen_doc_stems)
    require(not orphan_docs, f"orphan document artifacts without ok receipt: {orphan_docs}")
    orphan_covs = sorted(set(covs_by_stem.keys()) - seen_cov_stems)
    require(not orphan_covs, f"orphan coverage artifacts without paginated ok receipt: {orphan_covs}")
    unused_limits = sorted(set(limits_by_id.keys()) - used_limits)
    require(not unused_limits, f"unreferenced limits profiles in examples: {unused_limits}")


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
    doc_path = EXAMPLES / f"{stem}.document.json"
    cov_path = EXAMPLES / f"{stem}.coverage.json"

    if rec["outcome"] == "ok":
        require(doc_path.exists(), f"{stem}: missing paired document {doc_path.name}")
        doc = read_json(doc_path)
        require(
            rec["document_jcs_sha256"] == jcs_digest_via_goneat(doc_path),
            f"{stem}: document_jcs_sha256 mismatch",
        )
        if fmt_kind in ("pdf", "pptx"):
            require(cov_path.exists(), f"{stem}: paginated ok bundle missing {cov_path.name}")
            cov = read_json(cov_path)
            expected_subject_uri = f"urn:docprims:receipt:{jcs_hex_via_goneat(rec_path)}"
            check_ok_bundle_semantics(stem, rec, doc, lim_obj, cov=cov, expected_subject_uri=expected_subject_uri)
        else:
            require(not cov_path.exists(), f"{stem}: non-paginated bundle unexpected coverage file")
            check_ok_bundle_semantics(stem, rec, doc, lim_obj)
    else:
        require(not doc_path.exists(), f"{stem}: refused bundle must not have paired {doc_path.name}")
        require(not cov_path.exists(), f"{stem}: refused bundle must not have paired {cov_path.name}")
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
    mem_limits_by_id: dict[tuple[str, int], tuple[dict[str, object], str]] = {}
    for lim_file in [EXAMPLES / "default-limits.json"] + sorted(EXAMPLES.glob("*.limits.json")):
        assert_valid(limits_schema, lim_file)
        lim_obj = read_json(lim_file)
        key = (str(lim_obj["profile_id"]), int(lim_obj["revision"]))  # type: ignore[arg-type]
        require(key not in limits_by_id, f"duplicate limits profile key {key}")
        lim_sha = jcs_digest_via_goneat(lim_file)
        limits_by_id[key] = (lim_file, lim_obj, lim_sha)
        mem_limits_by_id[key] = (lim_obj, lim_sha)

    mem_docs_by_stem: dict[str, tuple[dict[str, object], str]] = {}
    for doc_file in sorted(EXAMPLES.glob("*.document.json")):
        assert_valid(doc_schema, doc_file)
        d_stem = doc_file.name[: -len(".document.json")]
        mem_docs_by_stem[d_stem] = (read_json(doc_file), jcs_digest_via_goneat(doc_file))

    mem_covs_by_stem: dict[str, dict[str, object]] = {}
    for cov_file in sorted(EXAMPLES.glob("*.coverage.json")):
        assert_valid(CRUCIBLE_COV_SCHEMA, cov_file)
        c_stem = cov_file.name[: -len(".coverage.json")]
        mem_covs_by_stem[c_stem] = read_json(cov_file)

    mem_receipts_by_stem: dict[str, tuple[dict[str, object], str]] = {}
    for rec_file in sorted(EXAMPLES.glob("*.receipt.json")):
        assert_valid(receipt_schema, rec_file)
        rec = read_json(rec_file)
        stem = rec_file.name[: -len(".receipt.json")]
        check_bundle_tie_out(stem, rec_file, rec, limits_by_id)
        mem_receipts_by_stem[stem] = (rec, jcs_hex_via_goneat(rec_file))

    check_bundle_directory_semantics(mem_receipts_by_stem, mem_docs_by_stem, mem_covs_by_stem, mem_limits_by_id)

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
    # Format-specific locator & ordering negative controls across XLSX, DOCX, XML, and PPTX
    bad_xlsx_rows = copy.deepcopy(ex6_doc)
    bad_xlsx_rows["blocks"][0]["loc"]["row_1based"] = 3  # type: ignore[index]
    bad_xlsx_rows["blocks"][1]["loc"]["row_1based"] = 1  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_xlsx_rows, "xlsx", "xlsx-decreasing-row-1based"),
        "xlsx decreasing row_1based (3, 1, 4)",
    )
    bad_xlsx_part = copy.deepcopy(ex6_doc)
    bad_xlsx_part["blocks"][0]["loc"]["part"] = "../outside.xml"  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_xlsx_part, "xlsx", "xlsx-escaping-loc-part"),
        "xlsx loc.part escaping xl/",
    )
    bad_xlsx_sheet_order = copy.deepcopy(ex6_doc)
    bad_xlsx_sheet_order["blocks"][0]["loc"]["sheet_index"] = 1  # type: ignore[index]
    bad_xlsx_sheet_order["blocks"][1]["loc"]["sheet_index"] = 0  # type: ignore[index]
    bad_xlsx_sheet_order["blocks"][1]["loc"]["part"] = "xl/worksheets/sheet2.xml"  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_xlsx_sheet_order, "xlsx", "xlsx-decreasing-sheet-index"),
        "xlsx decreasing sheet_index",
    )
    bad_xml_loc = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "Hello",
        "blocks": [
            {
                "id": "b0",
                "kind": "xml:text",
                "text": "Hello",
                "doc_text_range": {"start_byte": 0, "end_byte": 5},
                "loc": {"kind": "xml:locator", "index": 42},
            }
        ],
    }
    assert_semantic_failure(
        lambda: check_document_invariants(bad_xml_loc, "xml", "xml-nonmonotonic-index"),
        "xml:locator.index=42 on b0",
    )

    # Required leaf-trimming controls (XML, DOCX, PPTX, PDF reject '   ' and ' padded '; XLSX preserves cell padding)
    valid_xlsx_padded = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "\t padded ",
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": "\t padded ",
                "cells": ["", " padded "],
                "doc_text_range": {"start_byte": 0, "end_byte": 9},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet1.xml", "sheet_index": 0, "sheet_name": "S1", "row_1based": 1},
            }
        ],
    }
    check_document_invariants(valid_xlsx_padded, "xlsx", "valid-xlsx-cell-padding")

    for untrimmed_txt in ("   ", " padded "):
        u_len = len(untrimmed_txt.encode("utf-8"))
        bad_xml_trim = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": untrimmed_txt,
            "blocks": [
                {
                    "id": "b0",
                    "kind": "xml:text",
                    "text": untrimmed_txt,
                    "doc_text_range": {"start_byte": 0, "end_byte": u_len},
                    "loc": {"kind": "xml:locator", "index": 0},
                }
            ],
        }
        assert_semantic_failure(
            lambda d=bad_xml_trim: check_document_invariants(d, "xml", "xml-untrimmed"),
            f"xml:text untrimmed leaf {untrimmed_txt!r}",
        )
        bad_docx_trim = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": untrimmed_txt,
            "blocks": [
                {
                    "id": "b0",
                    "kind": "docx:paragraph",
                    "text": untrimmed_txt,
                    "doc_text_range": {"start_byte": 0, "end_byte": u_len},
                    "loc": {"kind": "docx:locator", "part": "word/document.xml", "paragraph_index": 0},
                }
            ],
        }
        assert_semantic_failure(
            lambda d=bad_docx_trim: check_document_invariants(d, "docx", "docx-untrimmed"),
            f"docx:paragraph untrimmed leaf {untrimmed_txt!r}",
        )
        bad_pptx_trim = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": untrimmed_txt,
            "pages": [
                {
                    "page": 1,
                    "width_mpt": 960000,
                    "height_mpt": 540000,
                    "rotation_deg": 0,
                    "line_count": 1,
                    "utf8_bytes": u_len,
                    "scalar_count": len(untrimmed_txt),
                    "image_count": 0,
                    "unmapped_glyph_count": 0,
                }
            ],
            "blocks": [
                {
                    "id": "p1",
                    "kind": "pptx:slide",
                    "doc_text_range": {"start_byte": 0, "end_byte": u_len},
                    "children": ["b0"],
                    "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1},
                },
                {
                    "id": "b0",
                    "kind": "pptx:paragraph",
                    "parent": "p1",
                    "text": untrimmed_txt,
                    "doc_text_range": {"start_byte": 0, "end_byte": u_len},
                    "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1, "paragraph_index": 0},
                },
            ],
        }
        assert_semantic_failure(
            lambda d=bad_pptx_trim: check_document_invariants(d, "pptx", "pptx-untrimmed"),
            f"pptx:paragraph untrimmed leaf {untrimmed_txt!r}",
        )
        bad_pdf_trim = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": untrimmed_txt,
            "pages": [
                {
                    "page": 1,
                    "width_mpt": 612000,
                    "height_mpt": 792000,
                    "rotation_deg": 0,
                    "line_count": 1,
                    "utf8_bytes": u_len,
                    "scalar_count": len(untrimmed_txt),
                    "image_count": 0,
                    "unmapped_glyph_count": 0,
                }
            ],
            "blocks": [
                {
                    "id": "p1",
                    "kind": "pdf:page",
                    "doc_text_range": {"start_byte": 0, "end_byte": u_len},
                    "children": ["b0"],
                    "loc": {"kind": "pdf:locator", "page": 1, "bbox_mpt": [72000, 72000, 144000, 84000]},
                },
                {
                    "id": "b0",
                    "kind": "pdf:line",
                    "parent": "p1",
                    "text": untrimmed_txt,
                    "doc_text_range": {"start_byte": 0, "end_byte": u_len},
                    "loc": {"kind": "pdf:locator", "page": 1, "bbox_mpt": [72000, 72000, 144000, 84000]},
                },
            ],
        }
        assert_semantic_failure(
            lambda d=bad_pdf_trim: check_document_invariants(d, "pdf", "pdf-untrimmed"),
            f"pdf:line untrimmed leaf {untrimmed_txt!r}",
        )

    # Format-specific quality.reasons & PPTX zero-rotation/zero-unmapped invariants
    nonpag_sample_blocks: dict[str, list[dict[str, object]]] = {
        "xml": [{"id": "b0", "kind": "xml:text", "text": "Hi", "doc_text_range": {"start_byte": 0, "end_byte": 2}, "loc": {"kind": "xml:locator", "index": 0}}],
        "docx": [{"id": "b0", "kind": "docx:paragraph", "text": "Hi", "doc_text_range": {"start_byte": 0, "end_byte": 2}, "loc": {"kind": "docx:locator", "part": "word/document.xml", "paragraph_index": 0}}],
        "xlsx": [{"id": "b0", "kind": "xlsx:row", "text": "Hi", "cells": ["Hi"], "doc_text_range": {"start_byte": 0, "end_byte": 2}, "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet1.xml", "sheet_index": 0, "sheet_name": "S1", "row_1based": 1}}],
        "markdown": [{"id": "b0", "kind": "markdown:paragraph", "text": "Hi", "doc_text_range": {"start_byte": 0, "end_byte": 2}, "loc": {"kind": "text:locator", "start_line": 1}}],
        "html": [{"id": "b0", "kind": "html:paragraph", "text": "Hi", "doc_text_range": {"start_byte": 0, "end_byte": 2}, "loc": {"kind": "text:locator", "start_line": 1}}],
    }
    for np_fmt, np_blks in nonpag_sample_blocks.items():
        for illegal_rsn in ("image_only_pages", "undecodable_glyphs", "uncertain_reading_order"):
            bad_np_doc = {
                "capabilities": ["contract: docprims-extraction/v0"],
                "quality": {"status": "partial", "reasons": [illegal_rsn]},
                "text": "Hi",
                "blocks": copy.deepcopy(np_blks),
            }
            assert_semantic_failure(
                lambda d=bad_np_doc, f=np_fmt: check_document_invariants(d, f, f"{f}-illegal-{illegal_rsn}"),
                f"non-paginated {np_fmt} carrying {illegal_rsn}",
            )

    base_pptx_ok = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "Slide",
        "pages": [
            {
                "page": 1,
                "width_mpt": 960000,
                "height_mpt": 540000,
                "rotation_deg": 0,
                "line_count": 1,
                "utf8_bytes": 5,
                "scalar_count": 5,
                "image_count": 0,
                "unmapped_glyph_count": 0,
            }
        ],
        "blocks": [
            {
                "id": "p1",
                "kind": "pptx:slide",
                "doc_text_range": {"start_byte": 0, "end_byte": 5},
                "children": ["b0"],
                "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1},
            },
            {
                "id": "b0",
                "kind": "pptx:paragraph",
                "parent": "p1",
                "text": "Slide",
                "doc_text_range": {"start_byte": 0, "end_byte": 5},
                "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1, "paragraph_index": 0},
            },
        ],
    }
    bad_pptx_rot = copy.deepcopy(base_pptx_ok)
    bad_pptx_rot["pages"][0]["rotation_deg"] = 90  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_pptx_rot, "pptx", "pptx-nonzero-rotation"),
        "pptx rotation_deg=90 rejected",
    )
    bad_pptx_unmap = copy.deepcopy(base_pptx_ok)
    bad_pptx_unmap["pages"][0]["unmapped_glyph_count"] = 1  # type: ignore[index]
    bad_pptx_unmap["quality"] = {"status": "partial", "reasons": ["undecodable_glyphs"]}
    assert_semantic_failure(
        lambda: check_document_invariants(bad_pptx_unmap, "pptx", "pptx-nonzero-unmapped"),
        "pptx unmapped_glyph_count=1 + undecodable_glyphs rejected",
    )
    bad_pptx_uncertain = copy.deepcopy(base_pptx_ok)
    bad_pptx_uncertain["quality"] = {"status": "partial", "reasons": ["uncertain_reading_order"]}
    assert_semantic_failure(
        lambda: check_document_invariants(bad_pptx_uncertain, "pptx", "pptx-uncertain-reading-order"),
        "pptx uncertain_reading_order rejected",
    )
    for bad_docx_part, bad_docx_idx in (("word/header1.xml", 0), ("word/document.xml", 42)):
        bad_docx_doc = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": "Para",
            "blocks": [
                {
                    "id": "b0",
                    "kind": "docx:paragraph",
                    "text": "Para",
                    "doc_text_range": {"start_byte": 0, "end_byte": 4},
                    "loc": {"kind": "docx:locator", "part": bad_docx_part, "paragraph_index": bad_docx_idx},
                }
            ],
        }
        assert_semantic_failure(
            lambda d=bad_docx_doc: check_document_invariants(d, "docx", "docx-bad-locator"),
            f"docx invalid locator ({bad_docx_part}, {bad_docx_idx})",
        )
    bad_pptx_loc = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "Slide",
        "pages": [
            {
                "page": 1,
                "width_mpt": 960000,
                "height_mpt": 540000,
                "rotation_deg": 0,
                "line_count": 1,
                "utf8_bytes": 5,
                "scalar_count": 5,
                "image_count": 0,
                "unmapped_glyph_count": 0,
            }
        ],
        "blocks": [
            {
                "id": "p1",
                "kind": "pptx:slide",
                "doc_text_range": {"start_byte": 0, "end_byte": 5},
                "children": ["b0"],
                "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1},
            },
            {
                "id": "b0",
                "kind": "pptx:paragraph",
                "parent": "p1",
                "text": "Slide",
                "doc_text_range": {"start_byte": 0, "end_byte": 5},
                "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1, "paragraph_index": 42},
            },
        ],
    }
    assert_semantic_failure(
        lambda: check_document_invariants(bad_pptx_loc, "pptx", "pptx-nonmonotonic-para-idx"),
        "pptx:paragraph non-zero starting paragraph_index=42",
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

    # N13: Receipt format coupling, Phase-1 refusal precedence across all refusal kinds, & complete format/code/state/handler matrix
    ex4_rec = read_json(EXAMPLES / "ex4-early-input-refusal.receipt.json")
    ex4_lim = read_json(EXAMPLES / "ex4-early-input-refusal.limits.json")
    for over_input_fmt, over_input_refusal, posture in (
        ({"family": "unknown", "kind": "unknown"}, {"kind": "unsupported", "code": "unknown_format"}, {"state": "uninspected"}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "unsupported", "code": "format_disabled"}, {"state": "uninspected"}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "malformed", "code": "invalid_pdf_header"}, {"state": "uninspected"}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "encrypted", "code": "password_required"}, {"state": "encrypted", "handler": "standard"}),
    ):
        bad_ex4 = copy.deepcopy(ex4_rec)
        bad_ex4["format"] = over_input_fmt
        bad_ex4["refusal"] = over_input_refusal
        bad_ex4["security_posture"] = posture
        assert_semantic_failure(
            lambda r=bad_ex4: check_refused_bundle_semantics("ex4-phase1-precedence", r, ex4_lim),
            f"refusal {over_input_refusal['kind']}/{over_input_refusal['code']} must not bypass Phase-1 max_input_bytes",
        )

    # Phase 1 / Phase 2 / Phase 3 refusals claiming unencrypted or encrypted posture must fail BOTH schema and semantic checks
    for early_fmt, early_refusal in (
        ({"family": "pdf", "kind": "pdf"}, {"kind": "limit_exceeded", "code": "max_input_bytes", "budget": 1024}),
        ({"family": "unknown", "kind": "unknown"}, {"kind": "unsupported", "code": "unknown_format"}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "malformed", "code": "invalid_pdf_header"}),
    ):
        for bad_posture in (
            {"state": "unencrypted"},
            {"state": "encrypted", "handler": "standard"},
        ):
            bad_early = copy.deepcopy(ex4_rec)
            bad_early["format"] = early_fmt
            bad_early["input_bytes"] = 2048 if early_refusal["code"] == "max_input_bytes" else 512
            bad_early["refusal"] = early_refusal
            bad_early["security_posture"] = bad_posture
            assert_invalid_schema_obj(
                receipt_schema,
                bad_early,
                f"early refusal {early_refusal['code']} claiming posture {bad_posture['state']}",
            )
            assert_semantic_failure(
                lambda r=bad_early: check_refused_bundle_semantics("early-posture-mismatch", r, ex4_lim),
                f"semantic check for {early_refusal['code']} claiming posture {bad_posture['state']}",
            )

    # Shared-code & format/handler contradictions must fail BOTH schema and semantic checks
    ex3a_rec = read_json(EXAMPLES / "ex3a-cap50-refuse.receipt.json")
    ex3a_lim = read_json(EXAMPLES / "ex3a-cap50-refuse.limits.json")
    matrix_contradictions = [
        # Post-Phase-5 PDF refusal claiming uninspected
        ({"family": "pdf", "kind": "pdf"}, {"kind": "limit_exceeded", "code": "max_output_bytes", "budget": 50}, {"state": "uninspected"}),
        # XML/HTML max_object_depth claiming uninspected
        ({"family": "text", "kind": "xml"}, {"kind": "limit_exceeded", "code": "max_object_depth", "budget": 64}, {"state": "uninspected"}),
        ({"family": "text", "kind": "html"}, {"kind": "limit_exceeded", "code": "max_object_depth", "budget": 64}, {"state": "uninspected"}),
        # OOXML post-gate codes claiming uninspected
        ({"family": "ooxml", "kind": "docx"}, {"kind": "limit_exceeded", "code": "max_object_depth", "budget": 64}, {"state": "uninspected"}),
        ({"family": "ooxml", "kind": "docx"}, {"kind": "limit_exceeded", "code": "max_decoded_stream_bytes", "budget": 104857600}, {"state": "uninspected"}),
        ({"family": "ooxml", "kind": "xlsx"}, {"kind": "limit_exceeded", "code": "max_total_decoded_bytes", "budget": 419430400}, {"state": "uninspected"}),
        ({"family": "ooxml", "kind": "pptx"}, {"kind": "limit_exceeded", "code": "max_decompression_ratio", "budget": 200}, {"state": "uninspected"}),
        # Encrypted PDF dual-phase stream/filter refusals with empty_user_password=false / missing permissions_mask
        ({"family": "pdf", "kind": "pdf"}, {"kind": "limit_exceeded", "code": "max_filter_chain_length", "budget": 4}, {"state": "encrypted", "handler": "standard", "revision": 6, "empty_user_password": False}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "limit_exceeded", "code": "max_decoded_stream_bytes", "budget": 104857600}, {"state": "encrypted", "handler": "standard", "revision": 6, "empty_user_password": False}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "limit_exceeded", "code": "max_total_decoded_bytes", "budget": 419430400}, {"state": "encrypted", "handler": "standard", "revision": 6, "empty_user_password": False}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "limit_exceeded", "code": "max_decompression_ratio", "budget": 200}, {"state": "encrypted", "handler": "standard", "revision": 6, "empty_user_password": False}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "unsupported", "code": "unsupported_pdf_filter"}, {"state": "encrypted", "handler": "standard", "revision": 6, "empty_user_password": False}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "malformed", "code": "invalid_pdf_stream"}, {"state": "encrypted", "handler": "standard", "revision": 6, "empty_user_password": False}),
        # Format/handler cross-wiring contradictions
        ({"family": "pdf", "kind": "pdf"}, {"kind": "encrypted", "code": "encrypted_archive"}, {"state": "encrypted", "handler": "zip-crypto"}),
        ({"family": "ooxml", "kind": "docx"}, {"kind": "encrypted", "code": "encrypted_archive"}, {"state": "encrypted", "handler": "standard"}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "encrypted", "code": "password_required"}, {"state": "encrypted", "handler": "ooxml-cfb"}),
        ({"family": "pdf", "kind": "pdf"}, {"kind": "unsupported", "code": "unsupported_security_handler"}, {"state": "encrypted", "handler": "standard"}),
    ]
    for bad_fmt, bad_ref, bad_post in matrix_contradictions:
        bad_mat = copy.deepcopy(ex3a_rec)
        bad_mat["format"] = bad_fmt
        bad_mat["input_bytes"] = 512
        bad_mat["refusal"] = bad_ref
        bad_mat["security_posture"] = bad_post
        lbl = f"{bad_fmt['kind']}:{bad_ref['code']}:{bad_post['state']}:{bad_post.get('handler', '')}"
        assert_invalid_schema_obj(receipt_schema, bad_mat, f"schema matrix contradiction ({lbl})")
        assert_semantic_failure(
            lambda r=bad_mat: check_refused_bundle_semantics("matrix-contradiction", r, ex3a_lim),
            f"semantic matrix contradiction ({lbl})",
        )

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

    # N15: Cross-artifact digest tie-out, impossible uncertain_reading_order, PPTX slide-dimension consistency, and orphan artifact controls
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

    # Spurious uncertain_reading_order on zero-walked-page (max_pages=0) or completed zero-line PDF
    bad_ex8_uncertain = copy.deepcopy(ex8_doc)
    bad_ex8_uncertain["quality"] = {"status": "partial", "reasons": ["limit_truncated", "uncertain_reading_order"]}
    assert_semantic_failure(
        lambda: check_document_invariants(bad_ex8_uncertain, "pdf", "ex8-zero-pages-uncertain", cutoff_cause="max_pages"),
        "uncertain_reading_order on max_pages=0 zero-walked-page PDF rejected",
    )
    bad_blank_uncertain = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["uncertain_reading_order"]},
        "text": "",
        "pages": [
            {
                "page": 1,
                "width_mpt": 612000,
                "height_mpt": 792000,
                "rotation_deg": 0,
                "line_count": 0,
                "utf8_bytes": 0,
                "scalar_count": 0,
                "image_count": 0,
                "unmapped_glyph_count": 0,
            }
        ],
        "blocks": [],
    }
    assert_semantic_failure(
        lambda: check_document_invariants(bad_blank_uncertain, "pdf", "completed-blank-page-uncertain"),
        "uncertain_reading_order on completed blank zero-line PDF rejected",
    )

    # PPTX multi-slide dimension consistency (both width_mpt and height_mpt must agree across presentation slides)
    two_slide_pptx = copy.deepcopy(base_pptx_ok)
    two_slide_pptx["pages"].append(  # type: ignore[attr-defined]
        {
            "page": 2,
            "width_mpt": 960000,
            "height_mpt": 540000,
            "rotation_deg": 0,
            "line_count": 0,
            "utf8_bytes": 0,
            "scalar_count": 0,
            "image_count": 0,
            "unmapped_glyph_count": 0,
        }
    )
    check_document_invariants(two_slide_pptx, "pptx", "valid-two-slide-pptx")
    bad_pptx_width = copy.deepcopy(two_slide_pptx)
    bad_pptx_width["pages"][1]["width_mpt"] = 961000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_pptx_width, "pptx", "pptx-mismatched-slide-width"),
        "pptx mismatched slide width_mpt (960000 vs 961000) rejected",
    )
    bad_pptx_height = copy.deepcopy(two_slide_pptx)
    bad_pptx_height["pages"][1]["height_mpt"] = 541000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_document_invariants(bad_pptx_height, "pptx", "pptx-mismatched-slide-height"),
        "pptx mismatched slide height_mpt (540000 vs 541000) rejected",
    )

    # Orphan document/coverage artifacts when a receipt flips to outcome=='refused'
    mut_receipts_ex6_refused = copy.deepcopy(mem_receipts_by_stem)
    refused_ex6 = copy.deepcopy(mut_receipts_ex6_refused["ex6-xlsx-sparse-rows"][0])
    del refused_ex6["document_jcs_sha256"]
    del refused_ex6["quality"]
    refused_ex6["outcome"] = "refused"
    refused_ex6["refusal"] = {"kind": "malformed", "code": "invalid_xml"}
    mut_receipts_ex6_refused["ex6-xlsx-sparse-rows"] = (refused_ex6, "00" * 32)
    assert_semantic_failure(
        lambda: check_bundle_directory_semantics(
            mut_receipts_ex6_refused, mem_docs_by_stem, mem_covs_by_stem, mem_limits_by_id
        ),
        "refused receipt leaving orphan paired .document.json rejected",
    )
    mut_covs_orphan = copy.deepcopy(mem_covs_by_stem)
    mut_covs_orphan["ex3a-cap50-refuse"] = copy.deepcopy(ex1_cov)
    assert_semantic_failure(
        lambda: check_bundle_directory_semantics(
            mem_receipts_by_stem, mem_docs_by_stem, mut_covs_orphan, mem_limits_by_id
        ),
        "refused receipt leaving orphan paired .coverage.json rejected",
    )

    # PDF per-leaf 32-scalar glyph lower bound & mid-page rejected-candidate glyph reservation controls
    def make_single_line_pdf_bundle(line_str: str, *, truncated_mid_page: bool = False, max_blocks_val: int = 50000):
        b_len = len(line_str.encode("utf-8"))
        rsns = ["limit_truncated"] if truncated_mid_page else []
        st_val = "partial" if rsns else "complete"
        d_obj: dict[str, object] = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": st_val, "reasons": rsns},
            "text": line_str,
            "pages": [
                {
                    "page": 1,
                    "width_mpt": 612000,
                    "height_mpt": 792000,
                    "rotation_deg": 0,
                    "line_count": 1,
                    "utf8_bytes": b_len,
                    "scalar_count": len(line_str),
                    "image_count": 0,
                    "unmapped_glyph_count": 0,
                }
            ],
            "blocks": [
                {
                    "id": "p1",
                    "kind": "pdf:page",
                    "doc_text_range": {"start_byte": 0, "end_byte": b_len},
                    "children": ["b0"],
                    "loc": {"kind": "pdf:locator", "page": 1, "bbox_mpt": [72000, 72000, 200000, 84000]},
                },
                {
                    "id": "b0",
                    "kind": "pdf:line",
                    "parent": "p1",
                    "text": line_str,
                    "doc_text_range": {"start_byte": 0, "end_byte": b_len},
                    "loc": {"kind": "pdf:locator", "page": 1, "bbox_mpt": [72000, 72000, 200000, 84000]},
                },
            ],
        }
        r_obj: dict[str, object] = copy.deepcopy(ex2_rec := read_json(EXAMPLES / "ex2-two-page-all-scanned.receipt.json"))
        r_obj["quality"] = copy.deepcopy(d_obj["quality"])
        c_obj: dict[str, object] = {
            "capabilities": ["contract: coverage-attestation/v0"],
            "attestation_id": "urn:uuid:00000000-0000-4000-8000-000000000099",
            "subject": {"subject_uri": "urn:docprims:receipt:" + "ab" * 32},
            "emitter": {"name": "docprims", "version": "0.2.0", "relation": "producer"},
            "as_of": "2026-12-10T00:00:00Z",
            "coverage_state": st_val,
            "claims": [
                {"scope": {"prefix": "pages"}, "basis": "confirmed", "method": "enumerated", "volume": {"unit": "pages_enumerated", "observed": 1, "expected": 1}},
                {"scope": {"partition": {"page": "1"}}, "basis": "confirmed", "method": "enumerated", "volume": {"unit": "utf8_bytes", "observed": b_len}},
            ],
        }
        if truncated_mid_page:
            c_obj["gaps"] = [{"code": "limit_truncated", "scope": {"partition": {"page": "1"}}}]
        l_obj = copy.deepcopy(def_lim)
        l_obj["budgets"]["max_blocks"] = max_blocks_val  # type: ignore[index]
        if truncated_mid_page:
            l_obj["output_overflow"] = "truncate_partial"
        return r_obj, d_obj, c_obj, l_obj

    # 32-'A' single line fits in 1 glyph; 33-'A' single line requires >= 2 glyphs!
    r32, d32, c32, l32 = make_single_line_pdf_bundle("A" * 32)
    l32["budgets"]["max_positioned_glyphs"] = 1  # type: ignore[index]
    check_ok_bundle_semantics("pdf-32-scalars-1-glyph-ok", r32, d32, l32, cov=c32, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32)

    r33, d33, c33, l33 = make_single_line_pdf_bundle("A" * 33)
    l33["budgets"]["max_positioned_glyphs"] = 1  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("pdf-33-scalars-1-glyph-bad", r33, d33, l33, cov=c33, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32),
        "33-'A' pdf:line cannot pass with max_positioned_glyphs=1 (<= 32 scalars/glyph)",
    )
    # Mapped tabs and multi-space/33-scalar lines also cannot come from 1 glyph; 2x32-'A' + 1 isolated synthesized space fits in 2 glyphs
    for ws_line_33 in ("A" + "\t" * 31 + "B", "A" + " " * 31 + "B", "A" * 16 + " " + "B" * 16):
        rw, dw, cw, lw = make_single_line_pdf_bundle(ws_line_33)
        lw["budgets"]["max_positioned_glyphs"] = 1  # type: ignore[index]
        assert_semantic_failure(
            lambda r=rw, d=dw, c=cw, l=lw: check_ok_bundle_semantics(
                "pdf-ws-33-1-glyph-bad", r, d, l, cov=c, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32
            ),
            f"33-scalar whitespace line {ws_line_33!r} cannot pass with max_positioned_glyphs=1",
        )
    r65, d65, c65, l65 = make_single_line_pdf_bundle("A" * 32 + " " + "B" * 32)
    l65["budgets"]["max_positioned_glyphs"] = 2  # type: ignore[index]
    check_ok_bundle_semantics("pdf-65-isolated-space-2-glyphs-ok", r65, d65, l65, cov=c65, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32)

    # Uneven-run and clustered-space segmentation controls around isolated spaces
    for uneven_line, bad_glyph_cap in (
        ("A " + "B" * 63, 2),
        ("A" * 63 + " B", 2),
        ("A B " + "C" * 94, 3),
    ):
        ru, du, cu, lu = make_single_line_pdf_bundle(uneven_line)
        lu["budgets"]["max_positioned_glyphs"] = bad_glyph_cap  # type: ignore[index]
        assert_semantic_failure(
            lambda r=ru, d=du, c=cu, l=lu: check_ok_bundle_semantics(
                "pdf-uneven-isolated-space-bad", r, d, l, cov=c, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32
            ),
            f"uneven isolated-space line (len={len(uneven_line)}) cannot pass with max_positioned_glyphs={bad_glyph_cap}",
        )
        lu_ok = copy.deepcopy(lu)
        lu_ok["budgets"]["max_positioned_glyphs"] = bad_glyph_cap + 1  # type: ignore[index]
        check_ok_bundle_semantics(
            "pdf-uneven-isolated-space-ok", ru, du, lu_ok, cov=cu, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32
        )

    # Pure-space glyph non-item boundary controls (§4.5: all-space glyphs never form line items, so two adjacent ink scalars
    # can carry at most 31 trailing + 31 leading = 62 consecutive spaces; 63 consecutive spaces between 'A' and 'B' is unreachable!)
    r62s, d62s, c62s, l62s = make_single_line_pdf_bundle("A" + " " * 62 + "B")
    l62s["budgets"]["max_positioned_glyphs"] = 2  # type: ignore[index]
    check_ok_bundle_semantics(
        "pdf-62-spaces-2-glyphs-ok", r62s, d62s, l62s, cov=c62s, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32
    )
    r63s, d63s, c63s, l63s = make_single_line_pdf_bundle("A" + " " * 63 + "B")
    l63s["budgets"]["max_positioned_glyphs"] = 3  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "pdf-63-spaces-unreachable-bad", r63s, d63s, l63s, cov=c63s, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32
        ),
        "63 consecutive spaces between 'A' and 'B' cannot be produced by non-space line items under <= 32 scalars/glyph",
        expected_substr="unreachable under <= 32 scalars/glyph",
    )

    # 1 admitted line + 1 rejected mid-page line requires >= 2 positioned glyphs under BOTH max_output_bytes and max_blocks cutoffs!
    for cutoff_label, mb_val, mo_val in (("max_output_bytes", 50000, 2), ("max_blocks", 2, 52428800)):
        rt, dt, ct, lt = make_single_line_pdf_bundle("Hi", truncated_mid_page=True, max_blocks_val=mb_val)
        lt["budgets"]["max_output_bytes"] = mo_val  # type: ignore[index]
        lt["budgets"]["max_positioned_glyphs"] = 1  # type: ignore[index]
        assert_semantic_failure(
            lambda r=rt, d=dt, c=ct, l=lt: check_ok_bundle_semantics(
                f"pdf-midpage-{cutoff_label}-glyph1", r, d, l, cov=c, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32
            ),
            f"1 admitted line + rejected line under {cutoff_label} requires max_positioned_glyphs >= 2",
        )
        lt_ok2 = copy.deepcopy(lt)
        lt_ok2["budgets"]["max_positioned_glyphs"] = 2  # type: ignore[index]
        check_ok_bundle_semantics(
            f"pdf-midpage-{cutoff_label}-glyph2-ok", rt, dt, lt_ok2, cov=ct, expected_subject_uri="urn:docprims:receipt:" + "ab" * 32
        )

    # Schema-valid (budget=1) structural lower-bound controls on PDF (ex2), XLSX (ex6), DOCX, PPTX, and multi-leaf XML
    ex2_rec_full = read_json(EXAMPLES / "ex2-two-page-all-scanned.receipt.json")
    for pdf_struct_budget in ("max_content_operators", "max_objects", "max_object_depth"):
        bad_pdf_struct_lim = copy.deepcopy(def_lim)
        bad_pdf_struct_lim["budgets"][pdf_struct_budget] = 1  # type: ignore[index]
        assert_semantic_failure(
            lambda l=bad_pdf_struct_lim: check_ok_bundle_semantics(
                f"ex2-{pdf_struct_budget}-1", ex2_rec_full, ex2_doc, l, cov=ex2_cov, expected_subject_uri=ex2_subj
            ),
            f"2-page scanned PDF cannot succeed with {pdf_struct_budget}=1",
        )

    ex6_rec_full = read_json(EXAMPLES / "ex6-xlsx-sparse-rows.receipt.json")
    for xlsx_struct_budget in (
        "max_archive_entries",
        "max_object_depth",
        "max_decoded_stream_bytes",
        "max_total_decoded_bytes",
    ):
        bad_xlsx_struct_lim = copy.deepcopy(def_lim)
        bad_xlsx_struct_lim["budgets"][xlsx_struct_budget] = 1  # type: ignore[index]
        assert_semantic_failure(
            lambda l=bad_xlsx_struct_lim: check_ok_bundle_semantics(
                f"ex6-{xlsx_struct_budget}-1", ex6_rec_full, ex6_doc, l
            ),
            f"non-empty XLSX cannot succeed with {xlsx_struct_budget}=1",
        )

    # PPTX picture markup lower bounds (image_count=100) + rejected-candidate truncation structure (DOCX/XLSX/PPTX/XML)
    pptx_100_pics_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["image_only_pages"]},
        "text": "",
        "pages": [
            {
                "page": 1,
                "width_mpt": 960000,
                "height_mpt": 540000,
                "rotation_deg": 0,
                "line_count": 0,
                "utf8_bytes": 0,
                "scalar_count": 0,
                "image_count": 100,
                "unmapped_glyph_count": 0,
            }
        ],
        "blocks": [],
    }
    pptx_100_pics_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    pptx_100_pics_rec["format"] = {"family": "ooxml", "kind": "pptx"}
    pptx_100_pics_rec["quality"] = copy.deepcopy(pptx_100_pics_doc["quality"])
    pptx_100_pics_cov: dict[str, object] = {
        "capabilities": ["contract: coverage-attestation/v0"],
        "attestation_id": "urn:uuid:00000000-0000-4000-8000-000000000098",
        "subject": {"subject_uri": "urn:docprims:receipt:" + "cd" * 32},
        "emitter": {"name": "docprims", "version": "0.2.0", "relation": "producer"},
        "as_of": "2026-12-10T00:00:00Z",
        "coverage_state": "partial",
        "claims": [
            {"scope": {"prefix": "pages"}, "basis": "confirmed", "method": "enumerated", "volume": {"unit": "pages_enumerated", "observed": 1, "expected": 1}}
        ],
        "gaps": [{"code": "image_only", "scope": {"partition": {"page": "1"}}}],
    }
    for bad_pic_stream_b, bad_pic_tot_b in ((15, 419430400), (104857600, 60)):
        bad_pptx_pic_lim = copy.deepcopy(def_lim)
        bad_pptx_pic_lim["budgets"]["max_decoded_stream_bytes"] = bad_pic_stream_b  # type: ignore[index]
        bad_pptx_pic_lim["budgets"]["max_total_decoded_bytes"] = bad_pic_tot_b  # type: ignore[index]
        assert_semantic_failure(
            lambda l=bad_pptx_pic_lim: check_ok_bundle_semantics(
                "pptx-100-pics-underbudget",
                pptx_100_pics_rec,
                pptx_100_pics_doc,
                l,
                cov=pptx_100_pics_cov,
                expected_subject_uri="urn:docprims:receipt:" + "cd" * 32,
            ),
            f"PPTX with image_count=100 cannot pass stream={bad_pic_stream_b}/total={bad_pic_tot_b}",
        )

    # UTF-16 3-byte-UTF-8-heavy DOCX positive check (1000 '東' scalars = 3000 UTF-8 bytes, valid in ~2040-byte UTF-16 word/document.xml)
    cjk_str = "東" * 1000
    utf16_docx_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": cjk_str,
        "blocks": [
            {
                "id": "b0",
                "kind": "docx:paragraph",
                "text": cjk_str,
                "doc_text_range": {"start_byte": 0, "end_byte": 3000},
                "loc": {"kind": "docx:locator", "part": "word/document.xml", "paragraph_index": 0},
            }
        ],
    }
    utf16_docx_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    utf16_docx_rec["format"] = {"family": "ooxml", "kind": "docx"}
    utf16_docx_lim = copy.deepcopy(def_lim)
    utf16_docx_lim["budgets"]["max_decoded_stream_bytes"] = 2200  # type: ignore[index]
    utf16_docx_lim["budgets"]["max_total_decoded_bytes"] = 2500  # type: ignore[index]
    check_ok_bundle_semantics("utf16-cjk-docx-ok", utf16_docx_rec, utf16_docx_doc, utf16_docx_lim)

    # Zero-output truncate_partial depth & archive-entry bounds (DOCX depth=2, XLSX depth=3 & entries=3, PPTX depth=2, XML 1-leaf+1-rejected depth=1)
    cap0_trunc_lim = copy.deepcopy(def_lim)
    cap0_trunc_lim["output_overflow"] = "truncate_partial"
    cap0_trunc_lim["budgets"]["max_output_bytes"] = 0  # type: ignore[index]

    for z_fmt, z_bad_depth in (("docx", 2), ("xlsx", 3)):
        z_doc: dict[str, object] = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "partial", "reasons": ["limit_truncated"]},
            "text": "",
            "blocks": [],
        }
        z_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
        z_rec["format"] = {"family": "ooxml", "kind": z_fmt}
        z_rec["quality"] = copy.deepcopy(z_doc["quality"])
        z_lim = copy.deepcopy(cap0_trunc_lim)
        z_lim["budgets"]["max_object_depth"] = z_bad_depth  # type: ignore[index]
        assert_semantic_failure(
            lambda r=z_rec, d=z_doc, l=z_lim: check_ok_bundle_semantics(f"{z_fmt}-cap0-underdepth", r, d, l),
            f"zero-output truncated {z_fmt} still constructed rejected candidate leaf so depth={z_bad_depth} is impossible",
        )
    xlsx_cap0_entries3_lim = copy.deepcopy(cap0_trunc_lim)
    xlsx_cap0_entries3_lim["budgets"]["max_archive_entries"] = 3  # type: ignore[index]
    xlsx_cap0_doc = {"capabilities": ["contract: docprims-extraction/v0"], "quality": {"status": "partial", "reasons": ["limit_truncated"]}, "text": "", "blocks": []}
    xlsx_cap0_rec = copy.deepcopy(ex6_rec_full)
    xlsx_cap0_rec["quality"] = copy.deepcopy(xlsx_cap0_doc["quality"])
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-cap0-entries3", xlsx_cap0_rec, xlsx_cap0_doc, xlsx_cap0_entries3_lim),
        "zero-output truncated XLSX opened a worksheet for the rejected row so max_archive_entries=3 is impossible",
    )

    pptx_cap0_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": "",
        "pages": [{"page": 1, "width_mpt": 960000, "height_mpt": 540000, "rotation_deg": 0, "line_count": 0, "utf8_bytes": 0, "scalar_count": 0, "image_count": 0, "unmapped_glyph_count": 0}],
        "blocks": [],
    }
    pptx_cap0_rec = copy.deepcopy(pptx_100_pics_rec)
    pptx_cap0_rec["quality"] = copy.deepcopy(pptx_cap0_doc["quality"])
    pptx_cap0_cov = copy.deepcopy(pptx_100_pics_cov)
    pptx_cap0_cov["gaps"] = [{"code": "limit_truncated", "scope": {"partition": {"page": "1"}}}]
    pptx_cap0_lim = copy.deepcopy(cap0_trunc_lim)
    pptx_cap0_lim["budgets"]["max_object_depth"] = 2  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "pptx-cap0-underdepth", pptx_cap0_rec, pptx_cap0_doc, pptx_cap0_lim, cov=pptx_cap0_cov, expected_subject_uri="urn:docprims:receipt:" + "cd" * 32
        ),
        "zero-output mid-slide truncated PPTX constructed rejected <a:p> so max_object_depth=2 is impossible",
    )

    xml_trunc_1admitted_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": "A",
        "blocks": [{"id": "b0", "kind": "xml:text", "text": "A", "doc_text_range": {"start_byte": 0, "end_byte": 1}, "loc": {"kind": "xml:locator", "index": 0}}],
    }
    xml_trunc_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xml_trunc_rec["format"] = {"family": "text", "kind": "xml"}
    xml_trunc_rec["input_bytes"] = 32
    xml_trunc_rec["quality"] = copy.deepcopy(xml_trunc_1admitted_doc["quality"])
    xml_trunc_depth1_lim = copy.deepcopy(def_lim)
    xml_trunc_depth1_lim["output_overflow"] = "truncate_partial"
    xml_trunc_depth1_lim["budgets"]["max_blocks"] = 1  # type: ignore[index]
    xml_trunc_depth1_lim["budgets"]["max_object_depth"] = 1  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xml-trunc-2leaves-depth1", xml_trunc_rec, xml_trunc_1admitted_doc, xml_trunc_depth1_lim),
        "XML with 1 admitted leaf + 1 rejected leaf requires child element boundary (max_object_depth >= 2)",
    )

    # Impossible limit_truncated feasibility controls (PDF max_positioned_glyphs=3 with huge output budgets; XML input_bytes=16 with 1000 caps)
    bad_ex3b_unfeasible_lim = copy.deepcopy(ex3b_lim)
    bad_ex3b_unfeasible_lim["budgets"]["max_positioned_glyphs"] = 3  # type: ignore[index]
    bad_ex3b_unfeasible_lim["budgets"]["max_output_bytes"] = 1_000_000  # type: ignore[index]
    bad_ex3b_unfeasible_lim["budgets"]["max_blocks"] = 50_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "ex3b-impossible-truncation", ex3b_rec, ex3b_doc, bad_ex3b_unfeasible_lim, cov=ex3b_cov, expected_subject_uri=ex3b_subj
        ),
        "PDF with 3 positioned glyphs cannot trigger max_output_bytes=1000000 or max_blocks=50000 truncation",
    )

    bad_xml_unfeasible_rec = copy.deepcopy(xml_trunc_rec)
    bad_xml_unfeasible_rec["input_bytes"] = 16
    bad_xml_unfeasible_lim = copy.deepcopy(def_lim)
    bad_xml_unfeasible_lim["output_overflow"] = "truncate_partial"
    bad_xml_unfeasible_lim["budgets"]["max_blocks"] = 1000  # type: ignore[index]
    bad_xml_unfeasible_lim["budgets"]["max_output_bytes"] = 1000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "xml-impossible-truncation", bad_xml_unfeasible_rec, xml_trunc_1admitted_doc, bad_xml_unfeasible_lim
        ),
        "16-byte XML cannot trigger max_blocks=1000 or max_output_bytes=1000 truncation",
    )

    # 7-byte streaming-truncated XML prefix positive control (<a>X<b> under max_output_bytes=0, max_object_depth=2)
    xml_7b_trunc_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": "",
        "blocks": [],
    }
    xml_7b_trunc_rec: dict[str, object] = copy.deepcopy(xml_trunc_rec)
    xml_7b_trunc_rec["input_bytes"] = 7
    xml_7b_trunc_rec["quality"] = copy.deepcopy(xml_7b_trunc_doc["quality"])
    xml_7b_trunc_lim = copy.deepcopy(cap0_trunc_lim)
    xml_7b_trunc_lim["budgets"]["max_object_depth"] = 2  # type: ignore[index]
    check_ok_bundle_semantics("xml-7byte-prefix-trunc-ok", xml_7b_trunc_rec, xml_7b_trunc_doc, xml_7b_trunc_lim)
    xml_7b_depth1_lim = copy.deepcopy(xml_7b_trunc_lim)
    xml_7b_depth1_lim["budgets"]["max_object_depth"] = 1  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xml-7byte-prefix-trunc-depth1-bad", xml_7b_trunc_rec, xml_7b_trunc_doc, xml_7b_depth1_lim),
        "7-byte streaming-truncated XML (<a>X<b>) requires child start tag at depth 2",
        expected_substr="streaming-truncated XML at max_object_depth=1 requires input_bytes >= 8",
    )
    # Depth-conditioned repeated-boundary streaming XML controls:
    # 1) Alternating close/open positive boundary controls at depth 2:
    #    - 18-byte prefix '<r>A<x>A</x>ZZZ<x>' (k_cands=3, depth=2 -> 13 prefix tag bytes + 2 admitted bytes + 3-byte 'ZZZ' = 18 bytes)
    #      admits 'A\nA' (3 bytes) and legitimately rejects 'ZZZ' (3+1+3=7 > max_output_bytes=6)!
    xml_2adm_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": "A\nA",
        "blocks": [
            {"id": f"b{i}", "kind": "xml:text", "text": "A", "doc_text_range": {"start_byte": 2 * i, "end_byte": 2 * i + 1}, "loc": {"kind": "xml:locator", "index": i}}
            for i in range(2)
        ],
    }
    xml_2adm_rec_18: dict[str, object] = copy.deepcopy(xml_trunc_rec)
    xml_2adm_rec_18["input_bytes"] = 18
    xml_2adm_rec_18["quality"] = copy.deepcopy(xml_2adm_doc["quality"])
    xml_2adm_depth2_lim = copy.deepcopy(def_lim)
    xml_2adm_depth2_lim["output_overflow"] = "truncate_partial"
    xml_2adm_depth2_lim["budgets"]["max_object_depth"] = 2  # type: ignore[index]
    xml_2adm_depth2_lim["budgets"]["max_output_bytes"] = 6  # type: ignore[index]
    check_ok_bundle_semantics("xml-depth2-18bytes-alternating-close-open-ok", xml_2adm_rec_18, xml_2adm_doc, xml_2adm_depth2_lim)

    #    - 65-byte depth-2 document with 11 admitted 'A' leaves + 1 rejected 5-byte leaf (k_cands=12, depth=2 -> 45 prefix tag bytes,
    #      leaving up to 65 - 45 - 11 = 9 candidate bytes, e.g. 49 total markup bytes with closing '</r>' + 11 + 5 = 65 bytes)
    #      legitimately truncates at max_output_bytes=26 (21 + 1 + 5 = 27 > 26)!
    xml_11adm_text = "\n".join(["A"] * 11)
    xml_11adm_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": xml_11adm_text,
        "blocks": [
            {"id": f"b{i}", "kind": "xml:text", "text": "A", "doc_text_range": {"start_byte": 2 * i, "end_byte": 2 * i + 1}, "loc": {"kind": "xml:locator", "index": i}}
            for i in range(11)
        ],
    }
    xml_11adm_rec_65: dict[str, object] = copy.deepcopy(xml_trunc_rec)
    xml_11adm_rec_65["input_bytes"] = 65
    xml_11adm_rec_65["quality"] = copy.deepcopy(xml_11adm_doc["quality"])
    xml_11adm_depth2_lim = copy.deepcopy(def_lim)
    xml_11adm_depth2_lim["output_overflow"] = "truncate_partial"
    xml_11adm_depth2_lim["budgets"]["max_object_depth"] = 2  # type: ignore[index]
    xml_11adm_depth2_lim["budgets"]["max_output_bytes"] = 26  # type: ignore[index]
    check_ok_bundle_semantics("xml-depth2-65bytes-12cands-alternating-ok", xml_11adm_rec_65, xml_11adm_doc, xml_11adm_depth2_lim)

    # 2) Tight depth-2 repeated-boundary negative control vs depth-5 nested-open positive control:
    #    3 admitted 'A' leaves + 1 rejected leaf (k_cands=4): at depth=2, _min_streaming_xml_prefix_tags(4, 2) == 17 bytes
    #    ('<r>A<x>A</x>A<x>...' + 3 admitted bytes = 20 bytes), so input_bytes=23 leaves at most 3 candidate bytes (5+1+3=9 <= 10 -> impossible!),
    #    whereas at depth=5, _min_streaming_xml_prefix_tags(4, 5) == 15 bytes ('<r>A<a>A<b>A<c>XXXXX' -> 5 candidate bytes, 5+1+5=11 > 10 -> valid!).
    xml_3adm_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": "A\nA\nA",
        "blocks": [
            {"id": f"b{i}", "kind": "xml:text", "text": "A", "doc_text_range": {"start_byte": 2 * i, "end_byte": 2 * i + 1}, "loc": {"kind": "xml:locator", "index": i}}
            for i in range(3)
        ],
    }
    xml_3adm_rec_23: dict[str, object] = copy.deepcopy(xml_trunc_rec)
    xml_3adm_rec_23["input_bytes"] = 23
    xml_3adm_rec_23["quality"] = copy.deepcopy(xml_3adm_doc["quality"])
    xml_3adm_depth2_lim = copy.deepcopy(def_lim)
    xml_3adm_depth2_lim["output_overflow"] = "truncate_partial"
    xml_3adm_depth2_lim["budgets"]["max_object_depth"] = 2  # type: ignore[index]
    xml_3adm_depth2_lim["budgets"]["max_output_bytes"] = 10  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xml-depth2-repeated-boundary-23bytes-bad", xml_3adm_rec_23, xml_3adm_doc, xml_3adm_depth2_lim),
        "23-byte XML at max_object_depth=2 with 3 admitted leaves leaves at most 3 candidate bytes, so max_output_bytes=10 truncation is impossible",
        expected_substr="impossible limit_truncated claim",
    )
    xml_3adm_depth5_lim = copy.deepcopy(xml_3adm_depth2_lim)
    xml_3adm_depth5_lim["budgets"]["max_object_depth"] = 5  # type: ignore[index]
    check_ok_bundle_semantics("xml-depth5-nested-open-23bytes-ok", xml_3adm_rec_23, xml_3adm_doc, xml_3adm_depth5_lim)

    # Per-leaf framing markup lower bounds for 1,000 one-character leaves across XML, DOCX, PPTX, and XLSX
    k_many = 1000
    many_text = "\n".join(["A"] * k_many)

    xml_1000_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": many_text,
        "blocks": [
            {
                "id": f"b{i}",
                "kind": "xml:text",
                "text": "A",
                "doc_text_range": {"start_byte": 2 * i, "end_byte": 2 * i + 1},
                "loc": {"kind": "xml:locator", "index": i},
            }
            for i in range(k_many)
        ],
    }
    xml_1000_bad_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xml_1000_bad_rec["format"] = {"family": "text", "kind": "xml"}
    xml_1000_bad_rec["input_bytes"] = 1007
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xml-1000-leaves-1007bytes-bad", xml_1000_bad_rec, xml_1000_doc, def_lim),
        "1,000-leaf XML cannot fit in input_bytes=1007 without element delimiter tags",
    )

    docx_1000_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": many_text,
        "blocks": [
            {
                "id": f"b{i}",
                "kind": "docx:paragraph",
                "text": "A",
                "doc_text_range": {"start_byte": 2 * i, "end_byte": 2 * i + 1},
                "loc": {"kind": "docx:locator", "part": "word/document.xml", "paragraph_index": i},
            }
            for i in range(k_many)
        ],
    }
    docx_1000_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    docx_1000_rec["format"] = {"family": "ooxml", "kind": "docx"}
    docx_1000_bad_lim = copy.deepcopy(def_lim)
    docx_1000_bad_lim["budgets"]["max_decoded_stream_bytes"] = 1015  # type: ignore[index]
    docx_1000_bad_lim["budgets"]["max_total_decoded_bytes"] = 1030  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("docx-1000-leaves-1015stream-bad", docx_1000_rec, docx_1000_doc, docx_1000_bad_lim),
        "1,000-paragraph DOCX cannot pass with stream/total decoded budgets 1015/1030",
    )

    pptx_1000_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": many_text,
        "pages": [
            {
                "page": 1,
                "width_mpt": 960000,
                "height_mpt": 540000,
                "rotation_deg": 0,
                "line_count": k_many,
                "utf8_bytes": k_many,
                "scalar_count": k_many,
                "image_count": 0,
                "unmapped_glyph_count": 0,
            }
        ],
        "blocks": [
            {
                "id": "p1",
                "kind": "pptx:slide",
                "doc_text_range": {"start_byte": 0, "end_byte": 2 * k_many - 1},
                "children": [f"b{i}" for i in range(k_many)],
                "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1},
            }
        ]
        + [
            {
                "id": f"b{i}",
                "kind": "pptx:paragraph",
                "parent": "p1",
                "text": "A",
                "doc_text_range": {"start_byte": 2 * i, "end_byte": 2 * i + 1},
                "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1, "paragraph_index": i},
            }
            for i in range(k_many)
        ],
    }
    pptx_1000_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    pptx_1000_rec["format"] = {"family": "ooxml", "kind": "pptx"}
    pptx_1000_cov: dict[str, object] = {
        "capabilities": ["contract: coverage-attestation/v0"],
        "attestation_id": "urn:uuid:00000000-0000-4000-8000-000000000097",
        "subject": {"subject_uri": "urn:docprims:receipt:" + "ef" * 32},
        "emitter": {"name": "docprims", "version": "0.2.0", "relation": "producer"},
        "as_of": "2026-12-10T00:00:00Z",
        "coverage_state": "complete",
        "claims": [
            {"scope": {"prefix": "pages"}, "basis": "confirmed", "method": "enumerated", "volume": {"unit": "pages_enumerated", "observed": 1, "expected": 1}},
            {"scope": {"partition": {"page": "1"}}, "basis": "confirmed", "method": "enumerated", "volume": {"unit": "utf8_bytes", "observed": k_many}},
        ],
    }
    pptx_1000_bad_lim = copy.deepcopy(def_lim)
    pptx_1000_bad_lim["budgets"]["max_decoded_stream_bytes"] = 1015  # type: ignore[index]
    pptx_1000_bad_lim["budgets"]["max_total_decoded_bytes"] = 1060  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "pptx-1000-leaves-1015stream-bad",
            pptx_1000_rec,
            pptx_1000_doc,
            pptx_1000_bad_lim,
            cov=pptx_1000_cov,
            expected_subject_uri="urn:docprims:receipt:" + "ef" * 32,
        ),
        "1,000-paragraph PPTX cannot pass with stream/total decoded budgets 1015/1060",
    )

    xlsx_1000_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": many_text,
        "blocks": [
            {
                "id": f"b{i}",
                "kind": "xlsx:row",
                "text": "A",
                "cells": ["A"],
                "doc_text_range": {"start_byte": 2 * i, "end_byte": 2 * i + 1},
                "loc": {
                    "kind": "xlsx:locator",
                    "part": "xl/worksheets/sheet1.xml",
                    "sheet_index": 0,
                    "sheet_name": "S",
                    "row_1based": i + 1,
                },
            }
            for i in range(k_many)
        ],
    }
    xlsx_1000_bad_lim = copy.deepcopy(def_lim)
    xlsx_1000_bad_lim["budgets"]["max_decoded_stream_bytes"] = 25  # type: ignore[index]
    xlsx_1000_bad_lim["budgets"]["max_total_decoded_bytes"] = 71  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-1000-rows-25stream-bad", ex6_rec_full, xlsx_1000_doc, xlsx_1000_bad_lim),
        "1,000-row XLSX cannot pass with stream/total decoded budgets 25/71",
    )

    # OOXML decompression-ratio/grace ceiling checks on complete bundles (DOCX, XLSX, PPTX)
    strict_ratio_lim = copy.deepcopy(def_lim)
    strict_ratio_lim["budgets"]["decompression_ratio_grace_bytes"] = 0  # type: ignore[index]
    strict_ratio_lim["budgets"]["max_decompression_ratio"] = 1  # type: ignore[index]

    tiny_docx_rec = copy.deepcopy(utf16_docx_rec)
    tiny_docx_rec["input_bytes"] = 25
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("docx-ratio-ceiling-bad", tiny_docx_rec, utf16_docx_doc, strict_ratio_lim),
        "complete DOCX exceeding decompression_ratio_grace_bytes=0 and max_decompression_ratio=1 at input_bytes=25 rejected",
    )
    tiny_xlsx_rec = copy.deepcopy(ex6_rec_full)
    tiny_xlsx_rec["input_bytes"] = 25
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-ratio-ceiling-bad", tiny_xlsx_rec, ex6_doc, strict_ratio_lim),
        "complete XLSX exceeding decompression_ratio_grace_bytes=0 and max_decompression_ratio=1 at input_bytes=25 rejected",
    )
    tiny_pptx_rec = copy.deepcopy(pptx_100_pics_rec)
    tiny_pptx_rec["input_bytes"] = 25
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "pptx-ratio-ceiling-bad",
            tiny_pptx_rec,
            pptx_100_pics_doc,
            strict_ratio_lim,
            cov=pptx_100_pics_cov,
            expected_subject_uri="urn:docprims:receipt:" + "cd" * 32,
        ),
        "complete PPTX exceeding decompression_ratio_grace_bytes=0 and max_decompression_ratio=1 at input_bytes=25 rejected",
    )

    # XLSX aggregate distinct-literal stream-capacity and decompression-ratio controls (1 row, 100 distinct ~1,000-byte literals)
    lit_cells_100 = [f"L{i:03d}_" + ("X" * 997) for i in range(100)]
    lit_row_text = "\t".join(lit_cells_100)
    xlsx_100lits_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": lit_row_text,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": lit_row_text,
                "cells": lit_cells_100,
                "doc_text_range": {"start_byte": 0, "end_byte": len(lit_row_text)},
                "loc": {
                    "kind": "xlsx:locator",
                    "part": "xl/worksheets/sheet1.xml",
                    "sheet_index": 0,
                    "sheet_name": "S",
                    "row_1based": 1,
                },
            }
        ],
    }
    xlsx_100lits_rec_ok: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_100lits_rec_ok["input_bytes"] = 120_000
    check_ok_bundle_semantics("xlsx-100lits-baseline-ok", xlsx_100lits_rec_ok, xlsx_100lits_doc, def_lim)

    xlsx_100lits_stream2000_lim = copy.deepcopy(def_lim)
    xlsx_100lits_stream2000_lim["budgets"]["max_decoded_stream_bytes"] = 2000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "xlsx-100lits-stream2000-bad", xlsx_100lits_rec_ok, xlsx_100lits_doc, xlsx_100lits_stream2000_lim
        ),
        "100 distinct ~1KB XLSX literals on 1 worksheet cannot fit into worksheet + sharedStrings with max_decoded_stream_bytes=2000",
        expected_substr="sharedStrings stream ceiling",
    )
    # Aggregate ratio-only negative control (input_bytes=60022 -> compressed_avail=60000 >= per-stream max_lit_stream, so per-stream
    # ratio passes while aggregate decoded bytes > 60000 fails strictly on aggregate ceiling!)
    xlsx_100lits_agg_ratio_rec = copy.deepcopy(xlsx_100lits_rec_ok)
    xlsx_100lits_agg_ratio_rec["input_bytes"] = 60_022
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "xlsx-100lits-aggregate-ratio-bad", xlsx_100lits_agg_ratio_rec, xlsx_100lits_doc, strict_ratio_lim
        ),
        "100 distinct ~1KB XLSX literals cannot pass input_bytes=60022 with grace=0 and ratio=1",
        expected_substr="ratio",
    )
    # Archive-entry constrained sharedStrings omission control: max_archive_entries=4 leaves room only for the 3 mandatory parts +
    # sheet1.xml (no sharedStrings.xml!), forcing all ~100KB literals inline into sheet1.xml (> max_decoded_stream_bytes=60000)!
    xlsx_100lits_entries4_lim = copy.deepcopy(def_lim)
    xlsx_100lits_entries4_lim["budgets"]["max_archive_entries"] = 4  # type: ignore[index]
    xlsx_100lits_entries4_lim["budgets"]["max_decoded_stream_bytes"] = 60_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "xlsx-100lits-entries4-no-sharedstrings-bad", xlsx_100lits_rec_ok, xlsx_100lits_doc, xlsx_100lits_entries4_lim
        ),
        "max_archive_entries=4 precludes sharedStrings.xml, so 100KB literals cannot fit in max_decoded_stream_bytes=60000",
        expected_substr="without sharedStrings requires >=",
    )
    # Multi-worksheet dilution control: adding 4 lightly populated worksheets (sheet2..sheet5) cannot supply sheet1's ~100KB literals
    # when max_decoded_stream_bytes=40000 (sheet1 + sharedStrings can hold at most ~80KB total)!
    xlsx_diluted_blocks = copy.deepcopy(xlsx_100lits_doc["blocks"])  # type: ignore[arg-type]
    xlsx_diluted_text_parts = [lit_row_text]
    curr_end = len(lit_row_text)
    for s_idx in range(1, 5):
        s_start = curr_end + 1
        s_end = s_start + 1
        curr_end = s_end
        xlsx_diluted_text_parts.append("Z")
        xlsx_diluted_blocks.append(  # type: ignore[attr-defined]
            {
                "id": f"b{s_idx}",
                "kind": "xlsx:row",
                "text": "Z",
                "cells": ["Z"],
                "doc_text_range": {"start_byte": s_start, "end_byte": s_end},
                "loc": {
                    "kind": "xlsx:locator",
                    "part": f"xl/worksheets/sheet{s_idx + 1}.xml",
                    "sheet_index": s_idx,
                    "sheet_name": f"S{s_idx + 1}",
                    "row_1based": 1,
                },
            }
        )
    xlsx_diluted_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "\n".join(xlsx_diluted_text_parts),
        "blocks": xlsx_diluted_blocks,
    }
    xlsx_diluted_stream40k_lim = copy.deepcopy(def_lim)
    xlsx_diluted_stream40k_lim["budgets"]["max_decoded_stream_bytes"] = 40_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "xlsx-multi-sheet-dilution-bad", xlsx_100lits_rec_ok, xlsx_diluted_doc, xlsx_diluted_stream40k_lim
        ),
        "lightly populated sibling worksheets cannot store sheet1's 100KB literals under max_decoded_stream_bytes=40000",
        expected_substr="sharedStrings stream ceiling",
    )
    # Indivisible large-literal packing control: 3 distinct 31,000-byte literals on sheet1 with max_archive_entries=5 and
    # max_decoded_stream_bytes=50000 (sheet1 fits at most ONE 31KB literal inline; sharedStrings fits at most ONE 31KB literal;
    # the 3rd 31KB literal cannot be split across streams!)
    lit_31k = [f"BIG{i}_" + ("Q" * 30_995) for i in range(3)]
    lit_31k_text = "\t".join(lit_31k)
    xlsx_3x31k_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": lit_31k_text,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": lit_31k_text,
                "cells": lit_31k,
                "doc_text_range": {"start_byte": 0, "end_byte": len(lit_31k_text)},
                "loc": {
                    "kind": "xlsx:locator",
                    "part": "xl/worksheets/sheet1.xml",
                    "sheet_index": 0,
                    "sheet_name": "S",
                    "row_1based": 1,
                },
            }
        ],
    }
    xlsx_3x31k_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_3x31k_rec["input_bytes"] = 120_000
    xlsx_3x31k_bad_lim = copy.deepcopy(def_lim)
    xlsx_3x31k_bad_lim["budgets"]["max_archive_entries"] = 5  # type: ignore[index]
    xlsx_3x31k_bad_lim["budgets"]["max_decoded_stream_bytes"] = 50_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-3x31k-indivisible-bad", xlsx_3x31k_rec, xlsx_3x31k_doc, xlsx_3x31k_bad_lim),
        "three indivisible 31KB literals cannot pack into two 50KB streams (sheet1 + sharedStrings)",
        expected_substr="sharedStrings stream ceiling",
    )
    xlsx_3x31k_ok_lim = copy.deepcopy(xlsx_3x31k_bad_lim)
    xlsx_3x31k_ok_lim["budgets"]["max_decoded_stream_bytes"] = 63_000  # type: ignore[index]
    check_ok_bundle_semantics("xlsx-3x31k-indivisible-63k-ok", xlsx_3x31k_rec, xlsx_3x31k_doc, xlsx_3x31k_ok_lim)

    # Occurrence-multiplicity inline control (without sharedStrings): 3 copies of ONE 30,000-byte literal in 1 row with
    # max_archive_entries=4 (no sharedStrings.xml): fails both max_decoded_stream_bytes=50000 and max_total_decoded_bytes=50000!
    rep_30k = "R" * 30_000
    rep_30k_cells = [rep_30k, rep_30k, rep_30k]
    rep_30k_text = "\t".join(rep_30k_cells)
    xlsx_rep30k_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": rep_30k_text,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": rep_30k_text,
                "cells": rep_30k_cells,
                "doc_text_range": {"start_byte": 0, "end_byte": len(rep_30k_text)},
                "loc": {
                    "kind": "xlsx:locator",
                    "part": "xl/worksheets/sheet1.xml",
                    "sheet_index": 0,
                    "sheet_name": "S",
                    "row_1based": 1,
                },
            }
        ],
    }
    xlsx_rep30k_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_rep30k_rec["input_bytes"] = 120_000
    xlsx_rep30k_stream_bad_lim = copy.deepcopy(def_lim)
    xlsx_rep30k_stream_bad_lim["budgets"]["max_archive_entries"] = 4  # type: ignore[index]
    xlsx_rep30k_stream_bad_lim["budgets"]["max_decoded_stream_bytes"] = 50_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-rep30k-no-shared-stream50k-bad", xlsx_rep30k_rec, xlsx_rep30k_doc, xlsx_rep30k_stream_bad_lim),
        "3 inline occurrences of a 30KB literal without sharedStrings require >= 90KB in sheet1.xml (> 50KB stream cap)",
        expected_substr="without sharedStrings requires >=",
    )
    xlsx_rep30k_total_bad_lim = copy.deepcopy(def_lim)
    xlsx_rep30k_total_bad_lim["budgets"]["max_archive_entries"] = 4  # type: ignore[index]
    xlsx_rep30k_total_bad_lim["budgets"]["max_total_decoded_bytes"] = 50_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-rep30k-no-shared-total50k-bad", xlsx_rep30k_rec, xlsx_rep30k_doc, xlsx_rep30k_total_bad_lim),
        "3 inline occurrences of a 30KB literal without sharedStrings require >= 90KB total decoded bytes (> 50KB total cap)",
        expected_substr="without sharedStrings requires >=",
    )

    # Joint multi-worksheet overlapping-literal selection control: 3 worksheets with [A, B], [B, C], [A, C] where A, B, C are
    # distinct 30,000-byte literals under max_archive_entries=7 and max_decoded_stream_bytes=50000: each worksheet fits at most
    # ONE 30KB literal inline, requiring >= 2 of {A, B, C} in sharedStrings (>= 60KB > 50KB stream cap -> impossible!)
    lit_a30 = "A_" + ("X" * 29_998)
    lit_b30 = "B_" + ("Y" * 29_998)
    lit_c30 = "C_" + ("Z" * 29_998)
    tri_pairs = [(lit_a30, lit_b30), (lit_b30, lit_c30), (lit_a30, lit_c30)]
    tri_blocks: list[dict[str, object]] = []
    tri_texts: list[str] = []
    tri_off = 0
    for idx, (c1, c2) in enumerate(tri_pairs):
        rt = f"{c1}\t{c2}"
        tri_texts.append(rt)
        st = tri_off if idx == 0 else tri_off + 1
        en = st + len(rt)
        tri_off = en
        tri_blocks.append(
            {
                "id": f"b{idx}",
                "kind": "xlsx:row",
                "text": rt,
                "cells": [c1, c2],
                "doc_text_range": {"start_byte": st, "end_byte": en},
                "loc": {
                    "kind": "xlsx:locator",
                    "part": f"xl/worksheets/sheet{idx + 1}.xml",
                    "sheet_index": idx,
                    "sheet_name": f"S{idx + 1}",
                    "row_1based": 1,
                },
            }
        )
    xlsx_tri_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "\n".join(tri_texts),
        "blocks": tri_blocks,
    }
    xlsx_tri_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_tri_rec["input_bytes"] = 250_000
    xlsx_tri_bad_lim = copy.deepcopy(def_lim)
    xlsx_tri_bad_lim["budgets"]["max_archive_entries"] = 7  # type: ignore[index]
    xlsx_tri_bad_lim["budgets"]["max_decoded_stream_bytes"] = 50_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-triangle-overlapping-30k-bad", xlsx_tri_rec, xlsx_tri_doc, xlsx_tri_bad_lim),
        "three overlapping worksheets [A,B], [B,C], [A,C] of 30KB literals have no consistent 50KB sharedStrings allocation",
        expected_substr="no consistent joint sharedStrings/inline allocation",
    )
    xlsx_tri_ok_lim = copy.deepcopy(xlsx_tri_bad_lim)
    xlsx_tri_ok_lim["budgets"]["max_decoded_stream_bytes"] = 62_000  # type: ignore[index]
    check_ok_bundle_semantics("xlsx-triangle-overlapping-62k-ok", xlsx_tri_rec, xlsx_tri_doc, xlsx_tri_ok_lim)

    # Large-capacity > 40-item indivisibility control: 5 distinct 100,001-byte literals + 36 distinct 2-byte literals on sheet1
    # under max_archive_entries=5 and max_decoded_stream_bytes=300000 (at most TWO 100,001-byte literals fit in sheet1 and at
    # most TWO fit in sharedStrings, so 5 x 100,001 cannot pack even with > 40 total literals and cap=300,000!)
    lits_41 = [f"H{i}_" + ("M" * 99_998) for i in range(5)] + [f"{chr(65 + (i // 26))}{chr(65 + (i % 26))}" for i in range(36)]
    lits_41_text = "\t".join(lits_41)
    xlsx_41_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": lits_41_text,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": lits_41_text,
                "cells": lits_41,
                "doc_text_range": {"start_byte": 0, "end_byte": len(lits_41_text)},
                "loc": {
                    "kind": "xlsx:locator",
                    "part": "xl/worksheets/sheet1.xml",
                    "sheet_index": 0,
                    "sheet_name": "S",
                    "row_1based": 1,
                },
            }
        ],
    }
    xlsx_41_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_41_rec["input_bytes"] = 600_000
    xlsx_41_bad_lim = copy.deepcopy(def_lim)
    xlsx_41_bad_lim["budgets"]["max_archive_entries"] = 5  # type: ignore[index]
    xlsx_41_bad_lim["budgets"]["max_decoded_stream_bytes"] = 300_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-5x100k-plus-36x2-cap300k-bad", xlsx_41_rec, xlsx_41_doc, xlsx_41_bad_lim),
        "5 indivisible 100,001-byte literals + 36 small literals cannot pack into two 300,000-byte streams",
        expected_substr="sharedStrings stream ceiling",
    )

    # Equal-weight 40-item polynomial-time regression control: 40 distinct 1,001-byte literals with max_archive_entries=5 and
    # max_decoded_stream_bytes=21500 (20 inline + 20 shared fits comfortably and MUST complete in milliseconds, not exponential DFS!)
    lits_40eq = [f"E{i:02d}_" + ("K" * 997) for i in range(40)]
    lits_40eq_text = "\t".join(lits_40eq)
    xlsx_40eq_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": lits_40eq_text,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": lits_40eq_text,
                "cells": lits_40eq,
                "doc_text_range": {"start_byte": 0, "end_byte": len(lits_40eq_text)},
                "loc": {
                    "kind": "xlsx:locator",
                    "part": "xl/worksheets/sheet1.xml",
                    "sheet_index": 0,
                    "sheet_name": "S",
                    "row_1based": 1,
                },
            }
        ],
    }
    xlsx_40eq_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_40eq_rec["input_bytes"] = 60_000
    xlsx_40eq_ok_lim = copy.deepcopy(def_lim)
    xlsx_40eq_ok_lim["budgets"]["max_archive_entries"] = 5  # type: ignore[index]
    xlsx_40eq_ok_lim["budgets"]["max_decoded_stream_bytes"] = 21_500  # type: ignore[index]
    check_ok_bundle_semantics("xlsx-40x1001-cap21500-fast-ok", xlsx_40eq_rec, xlsx_40eq_doc, xlsx_40eq_ok_lim)

    # Joint stream + aggregate placement coupling controls (1-sheet repeated twice & 2-sheet shared once per sheet):
    # 1) Single worksheet with 3 distinct 20,000-byte literals, each repeated twice (`[V0, V0, V1, V1, V2, V2]`):
    #    Under entries=5 and stream=50000, sharedStrings fits at most TWO 20KB literals (40KB), forcing the 3rd literal inline
    #    TWICE (2 * 19999 = 39998 bytes), so aggregate decoded bytes >= 80,170 (> total=70000 and > ratio_cap=70000 at grace=0,
    #    and > ratio_cap=65000 at positive grace=10000)!
    v20_0 = "V0_" + ("P" * 19_997)
    v20_1 = "V1_" + ("Q" * 19_997)
    v20_2 = "V2_" + ("R" * 19_997)
    cells_1s_dup = [v20_0, v20_0, v20_1, v20_1, v20_2, v20_2]
    text_1s_dup = "\t".join(cells_1s_dup)
    xlsx_1s_dup_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": text_1s_dup,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": text_1s_dup,
                "cells": cells_1s_dup,
                "doc_text_range": {"start_byte": 0, "end_byte": len(text_1s_dup)},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet1.xml", "sheet_index": 0, "sheet_name": "S1", "row_1based": 1},
            }
        ],
    }
    xlsx_1s_dup_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_1s_dup_rec["input_bytes"] = 150_000
    xlsx_1s_dup_tot70k_lim = copy.deepcopy(def_lim)
    xlsx_1s_dup_tot70k_lim["budgets"]["max_archive_entries"] = 5  # type: ignore[index]
    xlsx_1s_dup_tot70k_lim["budgets"]["max_decoded_stream_bytes"] = 50_000  # type: ignore[index]
    xlsx_1s_dup_tot70k_lim["budgets"]["max_total_decoded_bytes"] = 70_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-1sheet-3x20k-dup-total70k-bad", xlsx_1s_dup_rec, xlsx_1s_dup_doc, xlsx_1s_dup_tot70k_lim),
        "1-sheet 3x20KB duplicated literals under stream=50000 require >= 80,170 aggregate decoded bytes (> total=70000)",
        expected_substr="no XLSX literal placement satisfies joint",
    )
    xlsx_1s_dup_rat70k_rec = copy.deepcopy(xlsx_1s_dup_rec)
    xlsx_1s_dup_rat70k_rec["input_bytes"] = 70_022
    xlsx_1s_dup_rat70k_lim = copy.deepcopy(strict_ratio_lim)
    xlsx_1s_dup_rat70k_lim["budgets"]["max_archive_entries"] = 5  # type: ignore[index]
    xlsx_1s_dup_rat70k_lim["budgets"]["max_decoded_stream_bytes"] = 50_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-1sheet-3x20k-dup-ratio70k-bad", xlsx_1s_dup_rat70k_rec, xlsx_1s_dup_doc, xlsx_1s_dup_rat70k_lim),
        "1-sheet 3x20KB duplicated literals under stream=50000 cannot pass grace=0, ratio=1, input_bytes=70022",
        expected_substr="no XLSX literal placement satisfies joint",
    )
    # Positive-grace aggregate ratio variant (grace=10000, ratio=1, input_bytes=70022 -> ratio_cap=70000; mandatory 15-byte parts
    # are <= grace, while sheet1 (~40KB > grace) + sharedStrings (~40KB > grace) sum to >= 80,125 > 70,000!)
    xlsx_1s_dup_posgrace_lim = copy.deepcopy(xlsx_1s_dup_rat70k_lim)
    xlsx_1s_dup_posgrace_lim["budgets"]["decompression_ratio_grace_bytes"] = 10_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-1sheet-3x20k-dup-posgrace-ratio-bad", xlsx_1s_dup_rat70k_rec, xlsx_1s_dup_doc, xlsx_1s_dup_posgrace_lim),
        "1-sheet 3x20KB duplicated literals exceed positive-grace=10000 over-grace ratio capacity 70000",
        expected_substr="no XLSX literal placement satisfies joint",
    )

    # 2) Two-worksheet variant where each worksheet contains `[V0, V1, V2]` once (entries=6, stream=50000):
    #    sharedStrings fits at most TWO of `{V0, V1, V2}`, forcing the 3rd inline on BOTH sheet1 and sheet2 (>= 80,151 bytes > 70,000)!
    cells_2s = [v20_0, v20_1, v20_2]
    row_2s = "\t".join(cells_2s)
    doc_text_2s = f"{row_2s}\n{row_2s}"
    xlsx_2s_dup_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": doc_text_2s,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": row_2s,
                "cells": cells_2s,
                "doc_text_range": {"start_byte": 0, "end_byte": len(row_2s)},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet1.xml", "sheet_index": 0, "sheet_name": "S1", "row_1based": 1},
            },
            {
                "id": "b1",
                "kind": "xlsx:row",
                "text": row_2s,
                "cells": cells_2s,
                "doc_text_range": {"start_byte": len(row_2s) + 1, "end_byte": len(doc_text_2s)},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet2.xml", "sheet_index": 1, "sheet_name": "S2", "row_1based": 1},
            },
        ],
    }
    xlsx_2s_tot70k_lim = copy.deepcopy(def_lim)
    xlsx_2s_tot70k_lim["budgets"]["max_archive_entries"] = 6  # type: ignore[index]
    xlsx_2s_tot70k_lim["budgets"]["max_decoded_stream_bytes"] = 50_000  # type: ignore[index]
    xlsx_2s_tot70k_lim["budgets"]["max_total_decoded_bytes"] = 70_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-2sheet-3x20k-total70k-bad", xlsx_1s_dup_rec, xlsx_2s_dup_doc, xlsx_2s_tot70k_lim),
        "2-sheet 3x20KB overlapping literals under stream=50000 require >= 80,151 aggregate decoded bytes (> total=70000)",
        expected_substr="no consistent joint sharedStrings/inline allocation",
    )
    xlsx_2s_rat70k_lim = copy.deepcopy(strict_ratio_lim)
    xlsx_2s_rat70k_lim["budgets"]["max_archive_entries"] = 6  # type: ignore[index]
    xlsx_2s_rat70k_lim["budgets"]["max_decoded_stream_bytes"] = 50_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("xlsx-2sheet-3x20k-ratio70k-bad", xlsx_1s_dup_rat70k_rec, xlsx_2s_dup_doc, xlsx_2s_rat70k_lim),
        "2-sheet 3x20KB overlapping literals under stream=50000 cannot pass grace=0, ratio=1, input_bytes=70022",
        expected_substr="no consistent joint sharedStrings/inline allocation",
    )

    # Stack-safe iterative multi-sheet overlapping-literal regression: 2 worksheets each containing the same 1,100 distinct
    # 5-byte values L0000..L1099 under default limits (all 1,100 fit in sharedStrings on the first iterative descent without RecursionError!)
    lits_1100 = [f"L{i:04d}" for i in range(1100)]
    row_1100 = "\t".join(lits_1100)
    txt_1100_2s = f"{row_1100}\n{row_1100}"
    xlsx_1100_2s_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": txt_1100_2s,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": row_1100,
                "cells": lits_1100,
                "doc_text_range": {"start_byte": 0, "end_byte": len(row_1100)},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet1.xml", "sheet_index": 0, "sheet_name": "S1", "row_1based": 1},
            },
            {
                "id": "b1",
                "kind": "xlsx:row",
                "text": row_1100,
                "cells": lits_1100,
                "doc_text_range": {"start_byte": len(row_1100) + 1, "end_byte": len(txt_1100_2s)},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet2.xml", "sheet_index": 1, "sheet_name": "S2", "row_1based": 1},
            },
        ],
    }
    xlsx_1100_2s_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_1100_2s_rec["input_bytes"] = 80_000
    check_ok_bundle_semantics("xlsx-2sheet-1100-overlapping-stack-safe-ok", xlsx_1100_2s_rec, xlsx_1100_2s_doc, def_lim)

    # Residual-resource OOXML mid-page truncation controls (DOCX, PPTX, and no-sharedStrings XLSX cannot spend already-consumed
    # stream/total/ratio bytes or forbidden sharedStrings row amplification to fake max_output_bytes truncation!)
    docx_res_text = "A" * 900
    docx_res_trunc_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": docx_res_text,
        "blocks": [
            {
                "id": "b0",
                "kind": "docx:paragraph",
                "text": docx_res_text,
                "doc_text_range": {"start_byte": 0, "end_byte": 900},
                "loc": {"kind": "docx:locator", "part": "word/document.xml", "paragraph_index": 0},
            }
        ],
    }
    docx_res_trunc_rec: dict[str, object] = copy.deepcopy(utf16_docx_rec)
    docx_res_trunc_rec["quality"] = copy.deepcopy(docx_res_trunc_doc["quality"])
    docx_res_trunc_lim = copy.deepcopy(def_lim)
    docx_res_trunc_lim["output_overflow"] = "truncate_partial"
    # Admitted 900 'A's + 15 root + 20 (2 paragraphs) + 1 rejected scalar = 936 bytes in word/document.xml;
    # at max_decoded_stream_bytes=950, only 14 residual XML bytes remain (<= 1 + 21 = 22 UTF-8 bytes), so 900 + 1 + 22 = 923 <= max_output_bytes=1200!
    docx_res_trunc_lim["budgets"]["max_decoded_stream_bytes"] = 950  # type: ignore[index]
    docx_res_trunc_lim["budgets"]["max_output_bytes"] = 1200  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("docx-residual-stream-impossible-trunc-bad", docx_res_trunc_rec, docx_res_trunc_doc, docx_res_trunc_lim),
        "DOCX with 936 consumed stream bytes out of 950 cannot materialize a >299-byte rejected paragraph to exceed max_output_bytes=1200",
        expected_substr="impossible limit_truncated claim",
    )

    pptx_res_trunc_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": docx_res_text,
        "pages": [
            {"page": 1, "width_mpt": 960000, "height_mpt": 540000, "rotation_deg": 0, "line_count": 1, "utf8_bytes": 900, "scalar_count": 900, "image_count": 0, "unmapped_glyph_count": 0}
        ],
        "blocks": [
            {"id": "p1", "kind": "pptx:slide", "doc_text_range": {"start_byte": 0, "end_byte": 900}, "children": ["b0"], "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1}},
            {"id": "b0", "kind": "pptx:paragraph", "parent": "p1", "text": docx_res_text, "doc_text_range": {"start_byte": 0, "end_byte": 900}, "loc": {"kind": "pptx:locator", "part": "ppt/slides/slide1.xml", "slide": 1, "paragraph_index": 0}},
        ],
    }
    pptx_res_trunc_rec: dict[str, object] = copy.deepcopy(pptx_100_pics_rec)
    pptx_res_trunc_rec["quality"] = copy.deepcopy(pptx_res_trunc_doc["quality"])
    pptx_res_trunc_cov = copy.deepcopy(pptx_100_pics_cov)
    pptx_res_trunc_cov["claims"] = [
        {"scope": {"prefix": "pages"}, "basis": "confirmed", "method": "enumerated", "volume": {"unit": "pages_enumerated", "observed": 1, "expected": 1}},
        {"scope": {"partition": {"page": "1"}}, "basis": "confirmed", "method": "enumerated", "volume": {"unit": "utf8_bytes", "observed": 900}},
    ]
    pptx_res_trunc_cov["gaps"] = [{"code": "limit_truncated", "scope": {"partition": {"page": "1"}}}]
    pptx_res_trunc_lim = copy.deepcopy(docx_res_trunc_lim)
    pptx_res_trunc_lim["budgets"]["max_decoded_stream_bytes"] = 960  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "pptx-residual-stream-impossible-trunc-bad",
            pptx_res_trunc_rec,
            pptx_res_trunc_doc,
            pptx_res_trunc_lim,
            cov=pptx_res_trunc_cov,
            expected_subject_uri="urn:docprims:receipt:" + "cd" * 32,
        ),
        "PPTX with 944 consumed slide bytes out of 960 cannot materialize a >299-byte rejected paragraph to exceed max_output_bytes=1200",
        expected_substr="impossible limit_truncated claim",
    )

    # XLSX mid-page truncation sparse-column vs no-sharedStrings controls:
    # 1) Valid sparse-column truncation positive control: 1 admitted 'A' row under max_archive_entries=4 (no sharedStrings) and
    #    max_decoded_stream_bytes=1000 can emit a sparse second row `<row r="2"><c r="XFD2"><v>0</v></c></row>` (16,383 tabs + 1 scalar =
    #    16,384 UTF-8 bytes from ~201 worksheet bytes), legitimately triggering `limit_truncated` at `max_output_bytes=5000`!
    xlsx_noshared_trunc_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": "A",
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": "A",
                "cells": ["A"],
                "doc_text_range": {"start_byte": 0, "end_byte": 1},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet1.xml", "sheet_index": 0, "sheet_name": "S1", "row_1based": 1},
            }
        ],
    }
    xlsx_noshared_trunc_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_noshared_trunc_rec["quality"] = copy.deepcopy(xlsx_noshared_trunc_doc["quality"])
    xlsx_sparse_trunc_ok_lim = copy.deepcopy(def_lim)
    xlsx_sparse_trunc_ok_lim["output_overflow"] = "truncate_partial"
    xlsx_sparse_trunc_ok_lim["budgets"]["max_archive_entries"] = 4  # type: ignore[index]
    xlsx_sparse_trunc_ok_lim["budgets"]["max_decoded_stream_bytes"] = 1000  # type: ignore[index]
    xlsx_sparse_trunc_ok_lim["budgets"]["max_output_bytes"] = 5000  # type: ignore[index]
    check_ok_bundle_semantics("xlsx-noshared-sparse-xfd-trunc-ok", xlsx_noshared_trunc_rec, xlsx_noshared_trunc_doc, xlsx_sparse_trunc_ok_lim)

    # 2) Above sparse ceiling (`> 16,383 + inline residual` = `16,434` bytes at `stream=100, entries=4`), no-sharedStrings XLSX
    #    still rejects fake shared-string row amplification (`max_output_bytes=20000`)!
    xlsx_noshared_trunc_bad_lim = copy.deepcopy(xlsx_sparse_trunc_ok_lim)
    xlsx_noshared_trunc_bad_lim["budgets"]["max_decoded_stream_bytes"] = 100  # type: ignore[index]
    xlsx_noshared_trunc_bad_lim["budgets"]["max_output_bytes"] = 20_000  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "xlsx-noshared-entries4-impossible-amp-trunc-bad", xlsx_noshared_trunc_rec, xlsx_noshared_trunc_doc, xlsx_noshared_trunc_bad_lim
        ),
        "XLSX with max_archive_entries=4 (no sharedStrings) and stream=100 cannot exceed sparse+inline ceiling (16434) to trigger max_output_bytes=20000",
        expected_substr="impossible limit_truncated claim",
    )

    # 3) Below-grace starting-state positive-grace joint ratio control: 1 admitted 'A', entries=5, stream=100000, grace=1000,
    #    ratio=1, input_bytes=100022 (ratio_cap=100000), max_output_bytes=500000001 -> worksheet + sharedStrings cannot BOTH grow
    #    to ~100KB when ratio_cap=100000 (their combined post-growth over-grace load is bounded by 100000, capping any candidate
    #    below ~261M UTF-8 bytes < 500000001)!
    xlsx_below_grace_rec = copy.deepcopy(xlsx_noshared_trunc_rec)
    xlsx_below_grace_rec["input_bytes"] = 100_022
    xlsx_below_grace_lim = copy.deepcopy(def_lim)
    xlsx_below_grace_lim["output_overflow"] = "truncate_partial"
    xlsx_below_grace_lim["budgets"]["max_archive_entries"] = 5  # type: ignore[index]
    xlsx_below_grace_lim["budgets"]["max_decoded_stream_bytes"] = 100_000  # type: ignore[index]
    xlsx_below_grace_lim["budgets"]["decompression_ratio_grace_bytes"] = 1000  # type: ignore[index]
    xlsx_below_grace_lim["budgets"]["max_decompression_ratio"] = 1  # type: ignore[index]
    xlsx_below_grace_lim["budgets"]["max_output_bytes"] = 500_000_001  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "xlsx-below-grace-post-growth-joint-ratio-bad", xlsx_below_grace_rec, xlsx_noshared_trunc_doc, xlsx_below_grace_lim
        ),
        "below-grace starting XLSX streams cannot both grow past grace=1000 to violate post-growth ratio_cap=100000 and exceed 500M output bytes",
        expected_substr="impossible limit_truncated claim",
    )

    # 4) Actual shared-literal membership control: cells `[B*70000, B*70000, A*80000]` with entries=5, stream=100000,
    #    input_bytes=1000000, max_output_bytes=100220002 under truncate_partial -> `B*70000` (repeated twice -> 139,998 inline bytes > 100KB)
    #    is FORCED into `sharedStrings.xml`, leaving `< 30KB` in `sharedStrings` so `A*80000` MUST be inline on `sheet1.xml` (leaving
    #    `< 20KB` on `sheet1`, `<= 1,330` cells reusing `B*70000`, `<= ~93.1M` candidate bytes < `100,000,000` needed)!
    b70k = "B" * 70_000
    a80k = "A" * 80_000
    mem_cells = [b70k, b70k, a80k]
    mem_text = "\t".join(mem_cells)
    xlsx_mem_trunc_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": mem_text,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": mem_text,
                "cells": mem_cells,
                "doc_text_range": {"start_byte": 0, "end_byte": len(mem_text)},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet1.xml", "sheet_index": 0, "sheet_name": "S1", "row_1based": 1},
            }
        ],
    }
    xlsx_mem_trunc_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_mem_trunc_rec["input_bytes"] = 1_000_000
    xlsx_mem_trunc_rec["quality"] = copy.deepcopy(xlsx_mem_trunc_doc["quality"])
    xlsx_mem_trunc_lim = copy.deepcopy(def_lim)
    xlsx_mem_trunc_lim["output_overflow"] = "truncate_partial"
    xlsx_mem_trunc_lim["budgets"]["max_archive_entries"] = 5  # type: ignore[index]
    xlsx_mem_trunc_lim["budgets"]["max_decoded_stream_bytes"] = 100_000  # type: ignore[index]
    xlsx_mem_trunc_lim["budgets"]["max_output_bytes"] = 100_220_002  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "xlsx-inline-only-literal-cannot-reuse-as-shared-bad", xlsx_mem_trunc_rec, xlsx_mem_trunc_doc, xlsx_mem_trunc_lim
        ),
        "inline-only 80KB literal cannot be reused as an uncharged sharedString when sharedStrings holds 70KB out of 100KB",
        expected_substr="no XLSX literal placement satisfies joint",
    )

    # Complete Markdown and HTML source-derived input_bytes lower bounds (validate schema + positive baseline first, then assert byte-floor rejection!)
    ascii_1000 = "A" * 1000
    for txt_fmt, blk_kind, loc_obj in (
        ("markdown", "markdown:paragraph", {"kind": "markdown:locator", "index": 0}),
        ("html", "html:paragraph", {"kind": "html:locator", "index": 0}),
    ):
        txt_1000_doc: dict[str, object] = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": ascii_1000,
            "blocks": [
                {
                    "id": "b0",
                    "kind": blk_kind,
                    "text": ascii_1000,
                    "doc_text_range": {"start_byte": 0, "end_byte": 1000},
                    "loc": loc_obj,
                }
            ],
        }
        txt_baseline_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
        txt_baseline_rec["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
        txt_baseline_rec["format"] = {"family": "text", "kind": txt_fmt}
        txt_baseline_rec["input_bytes"] = 1003 if txt_fmt == "html" else 1000
        check_ok_bundle_semantics(f"{txt_fmt}-1000chars-minbytes-ok", txt_baseline_rec, txt_1000_doc, def_lim)

        txt_1byte_rec = copy.deepcopy(txt_baseline_rec)
        txt_1byte_rec["input_bytes"] = 1
        assert_semantic_failure(
            lambda r=txt_1byte_rec, d=txt_1000_doc: check_ok_bundle_semantics(f"{txt_fmt}-1000chars-1byte-bad", r, d, def_lim),
            f"complete 1,000-char {txt_fmt} paragraph cannot succeed with input_bytes=1",
            expected_substr=f"{txt_fmt} requires input_bytes >=",
        )

    # Markdown and HTML code-block leading-indentation preservation, monotonic locator index, and trailing-whitespace rejection controls
    for c_fmt, h_kind, c_kind, loc_k in (
        ("markdown", "markdown:heading", "markdown:code", "markdown:locator"),
        ("html", "html:heading", "html:code", "html:locator"),
    ):
        indented_code = "    fn main() {\n        println!(\"hi\");\n    }"
        full_code_txt = f"Title\n{indented_code}"
        code_doc_ok: dict[str, object] = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": full_code_txt,
            "blocks": [
                {
                    "id": "b0",
                    "kind": h_kind,
                    "text": "Title",
                    "doc_text_range": {"start_byte": 0, "end_byte": 5},
                    "loc": {"kind": loc_k, "index": 0},
                },
                {
                    "id": "b1",
                    "kind": c_kind,
                    "text": indented_code,
                    "doc_text_range": {"start_byte": 6, "end_byte": len(full_code_txt.encode("utf-8"))},
                    "loc": {"kind": loc_k, "index": 1},
                },
            ],
        }
        code_rec_ok: dict[str, object] = copy.deepcopy(ex6_rec_full)
        code_rec_ok["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
        code_rec_ok["format"] = {"family": "text", "kind": c_fmt}
        code_rec_ok["input_bytes"] = 200
        check_ok_bundle_semantics(f"{c_fmt}-indented-code-ok", code_rec_ok, code_doc_ok, def_lim)

        # Go v0.2.0 tree capability negative control: Go does not implement markdown or html in v0.2.0
        bad_go_txt_ok_rec = copy.deepcopy(code_rec_ok)
        bad_go_txt_ok_rec["engine"] = {"name": "docprims", "tree": "go", "version": "0.2.0"}
        assert_semantic_failure(
            lambda r=bad_go_txt_ok_rec, d=code_doc_ok: check_ok_bundle_semantics(f"go-v02-{c_fmt}-ok-bad", r, d, def_lim),
            f"Go v0.2.0 outcome='ok' on {c_fmt} rejected",
            expected_substr="does not implement",
        )

        bad_loc_idx_doc = copy.deepcopy(code_doc_ok)
        bad_loc_idx_doc["blocks"][1]["loc"]["index"] = 5  # type: ignore[index]
        assert_semantic_failure(
            lambda r=code_rec_ok, d=bad_loc_idx_doc: check_ok_bundle_semantics(f"{c_fmt}-nonmonotonic-loc-bad", r, d, def_lim),
            f"{c_fmt} non-monotonic {loc_k}.index rejected",
            expected_substr="!= emitted leaf index",
        )
        bad_trailing_ws_code_doc = copy.deepcopy(code_doc_ok)
        bad_trailing_code = indented_code + "   "
        bad_full_txt = f"Title\n{bad_trailing_code}"
        bad_trailing_ws_code_doc["text"] = bad_full_txt
        bad_trailing_ws_code_doc["blocks"][1]["text"] = bad_trailing_code  # type: ignore[index]
        bad_trailing_ws_code_doc["blocks"][1]["doc_text_range"]["end_byte"] = len(bad_full_txt.encode("utf-8"))  # type: ignore[index]
        assert_semantic_failure(
            lambda r=code_rec_ok, d=bad_trailing_ws_code_doc: check_ok_bundle_semantics(f"{c_fmt}-trailing-ws-code-bad", r, d, def_lim),
            f"{c_fmt} {c_kind} with trailing spaces rejected",
            expected_substr="trailing whitespace",
        )

    # Disjoint HTML source-derived 143-byte 100-NUL blockquote/ul/li positive bundle control + v0.2.0 tree-dispatch refusal matrix controls
    nul_html_src = "<blockquote><ul><li>" + ("\x00" * 100) + "</li></ul></blockquote>"
    nul_html_extracted = extract_html_leaves_v0(nul_html_src)
    nul_leaf_txt = nul_html_extracted[0][1]
    nul_html_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": nul_leaf_txt,
        "blocks": [
            {
                "id": "b0",
                "kind": nul_html_extracted[0][0],
                "text": nul_leaf_txt,
                "doc_text_range": {"start_byte": 0, "end_byte": len(nul_leaf_txt.encode("utf-8"))},
                "loc": {"kind": "html:locator", "index": 0},
            }
        ],
    }
    nul_html_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    nul_html_rec["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
    nul_html_rec["format"] = {"family": "text", "kind": "html"}
    nul_html_rec["input_bytes"] = len(nul_html_src.encode("utf-8"))  # 143 bytes -> 1 disjoint 300-byte leaf passes 3x floor!
    check_ok_bundle_semantics("html-143byte-100nul-disjoint-ok", nul_html_rec, nul_html_doc, def_lim)

    # Source-derived `<pre>    X\n </pre>` and `<!-- <body> --><p>A</p>` complete bundle validation through check_ok_bundle_semantics
    for h_lbl, h_raw in (
        ("html-pre-lf-trailing-space-ok", "<pre>    X\n \t\n </pre>"),
        ("html-comment-body-ok", "<!-- <body> --><p>A</p>"),
    ):
        h_lvs = extract_html_leaves_v0(h_raw)
        h_txt = "\n".join(t for _, t in h_lvs)
        h_blks: list[dict[str, object]] = []
        h_off = 0
        for idx_h, (hk, ht) in enumerate(h_lvs):
            hb = len(ht.encode("utf-8"))
            st_h = 0 if idx_h == 0 else h_off + 1
            en_h = st_h + hb
            h_off = en_h
            h_blks.append(
                {
                    "id": f"b{idx_h}",
                    "kind": hk,
                    "text": ht,
                    "doc_text_range": {"start_byte": st_h, "end_byte": en_h},
                    "loc": {"kind": "html:locator", "index": idx_h},
                }
            )
        h_doc_obj: dict[str, object] = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": h_txt,
            "blocks": h_blks,
        }
        h_rec_obj: dict[str, object] = copy.deepcopy(nul_html_rec)
        h_rec_obj["input_bytes"] = len(h_raw.encode("utf-8"))
        check_ok_bundle_semantics(h_lbl, h_rec_obj, h_doc_obj, def_lim)

    # Integrated HTML finalized-DOM truncation & whole-tree max_object_depth precedence controls (§1.4, §5.2):
    # 1) Foster-parented `<!DOCTYPE html><table><tr><td><p>A</p></td></tr><p>B</p></table>` admits `[B]` (finalized DOM order!)
    #    under `truncate_partial` for BOTH `max_blocks=1` and `max_output_bytes=1`, and refuses under `output_overflow="refuse"`.
    foster_trunc_src = "<!DOCTYPE html><table><tr><td><p>A</p></td></tr><p>B</p></table>"
    for f_mb, f_mo, f_code in ((1, 52_428_800, "max_blocks"), (50_000, 1, "max_output_bytes")):
        f_lvs, f_tr = extract_and_admit_html_v0(
            foster_trunc_src, max_object_depth=64, max_blocks=f_mb, max_output_bytes=f_mo, overflow_policy="truncate_partial"
        )
        require(
            f_lvs == [("html:paragraph", "B")] and f_tr is True,
            f"foster-parented HTML truncate_partial ({f_code}) must emit [('html:paragraph', 'B')] in finalized DOM order, got {(f_lvs, f_tr)}",
        )
        f_doc_trunc: dict[str, object] = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "partial", "reasons": ["limit_truncated"]},
            "text": "B",
            "blocks": [
                {
                    "id": "b0",
                    "kind": "html:paragraph",
                    "text": "B",
                    "doc_text_range": {"start_byte": 0, "end_byte": 1},
                    "loc": {"kind": "html:locator", "index": 0},
                }
            ],
        }
        f_lim_trunc = copy.deepcopy(def_lim)
        f_lim_trunc["output_overflow"] = "truncate_partial"
        f_lim_trunc["budgets"]["max_blocks"] = f_mb  # type: ignore[index]
        f_lim_trunc["budgets"]["max_output_bytes"] = f_mo  # type: ignore[index]
        f_rec_trunc: dict[str, object] = copy.deepcopy(nul_html_rec)
        f_rec_trunc["input_bytes"] = len(foster_trunc_src.encode("utf-8"))
        f_rec_trunc["quality"] = copy.deepcopy(f_doc_trunc["quality"])
        check_ok_bundle_semantics(f"html-foster-trunc-{f_code}-ok", f_rec_trunc, f_doc_trunc, f_lim_trunc)

        assert_semantic_failure(
            lambda mb=f_mb, mo=f_mo: extract_and_admit_html_v0(
                foster_trunc_src, max_object_depth=64, max_blocks=mb, max_output_bytes=mo, overflow_policy="refuse"
            ),
            f"foster-parented HTML under refuse must fail {f_code}",
            expected_substr=f"limit_exceeded: {f_code}",
        )

    # 2) Trailing HTML depth violation after an early leaf (including inside `<template>`) fails closed with
    #    `limit_exceeded: max_object_depth` BEFORE Phase-5 `truncate_partial` leaf admission!
    for trailing_deep_html in (
        "<p>First</p><p>Second</p><div><div><div><span>Deep</span></div></div></div>",
        "<p>First</p><p>Second</p><template><div><div><span>DeepInTemplate</span></div></div></template>",
    ):
        # Depth is 6 (`html`=1, `body`=2, `div`=3, `div`=4, `div`=5, `span`=6; or `body`=2, `template`=3, `div`=4, `div`=5, `span`=6)
        assert_semantic_failure(
            lambda s=trailing_deep_html: extract_and_admit_html_v0(
                s, max_object_depth=5, max_blocks=1, max_output_bytes=5, overflow_policy="truncate_partial"
            ),
            "trailing HTML element exceeding max_object_depth=5 must refuse before truncate_partial admits early <p>First</p>",
            expected_substr="limit_exceeded: max_object_depth",
        )
        ok_deep_lvs, ok_deep_tr = extract_and_admit_html_v0(
            trailing_deep_html, max_object_depth=6, max_blocks=1, max_output_bytes=52_428_800, overflow_policy="truncate_partial"
        )
        require(
            ok_deep_lvs == [("html:paragraph", "First")] and ok_deep_tr is True,
            "HTML within max_object_depth=6 truncates cleanly to [('html:paragraph', 'First')]",
        )

    # HTML bundle with >= 1 candidate leaf cannot pass check_ok_bundle_semantics with max_object_depth=2,
    # and empty/0-leaf HTML bundle cannot pass check_ok_bundle_semantics with max_object_depth=1!
    bad_html_depth2_lim = copy.deepcopy(def_lim)
    bad_html_depth2_lim["budgets"]["max_object_depth"] = 2  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("html-depth2-bad", nul_html_rec, nul_html_doc, bad_html_depth2_lim),
        "HTML with emitted leaf cannot succeed at max_object_depth=2",
        expected_substr="max_object_depth >= 3",
    )
    empty_html_doc_ok: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "complete", "reasons": []},
        "text": "",
        "blocks": [],
    }
    empty_html_rec_ok: dict[str, object] = copy.deepcopy(nul_html_rec)
    empty_html_rec_ok["input_bytes"] = 0
    html_depth2_ok_lim = copy.deepcopy(def_lim)
    html_depth2_ok_lim["budgets"]["max_object_depth"] = 2  # type: ignore[index]
    check_ok_bundle_semantics("empty-html-depth2-ok", empty_html_rec_ok, empty_html_doc_ok, html_depth2_ok_lim)
    for ovf_pol in ("refuse", "truncate_partial"):
        bad_html_depth1_lim = copy.deepcopy(def_lim)
        bad_html_depth1_lim["output_overflow"] = ovf_pol
        bad_html_depth1_lim["budgets"]["max_object_depth"] = 1  # type: ignore[index]
        assert_semantic_failure(
            lambda l=bad_html_depth1_lim: check_ok_bundle_semantics("empty-html-depth1-bad", empty_html_rec_ok, empty_html_doc_ok, l),
            f"empty HTML bundle under {ovf_pol} cannot succeed at max_object_depth=1 (implicit head/body reach depth 2)",
            expected_substr="max_object_depth >= 2",
        )
        for zero_leaf_html in ("", "<!-- comment -->", "<script>1</script>", "<div></div>"):
            assert_semantic_failure(
                lambda s=zero_leaf_html, pol=ovf_pol: extract_and_admit_html_v0(
                    s, max_object_depth=1, max_blocks=0, max_output_bytes=0, overflow_policy=pol
                ),
                f"zero-leaf HTML {zero_leaf_html!r} under {ovf_pol} must fail max_object_depth=1",
                expected_substr="limit_exceeded: max_object_depth",
            )

    # Iterative EOF template unwinding controls: 1,100 unclosed `<template>`s and 600 `<template><p>`s must
    # deterministically refuse with `limit_exceeded: max_object_depth` (never RecursionError) under both overflow policies!
    for deep_tpl_html in (
        "<template>" * 1100,
        "<p>Early</p>" + ("<template>" * 1100),
        ("<template>" * 1100) + "Inner",
        "<body>" + ("<template><p>" * 600),
        "<p>Early</p><body>" + ("<template><p>" * 600),
    ):
        for ovf_pol, mb_cap, mo_cap in (("refuse", 50_000, 52_428_800), ("truncate_partial", 1, 5), ("truncate_partial", 0, 0)):
            assert_semantic_failure(
                lambda s=deep_tpl_html, pol=ovf_pol, mb=mb_cap, mo=mo_cap: extract_and_admit_html_v0(
                    s, max_object_depth=64, max_blocks=mb, max_output_bytes=mo, overflow_policy=pol
                ),
                f"deep unclosed <template> chain (len={len(deep_tpl_html)}) under {ovf_pol} must refuse max_object_depth without RecursionError",
                expected_substr="limit_exceeded: max_object_depth",
            )

    # XLSX ASCII trim-whitespace boolean decoding (`TRIM_WS` only) and nested `<rPh>` phonetic-guide pruning controls (§2.2)
    require(
        decode_xlsx_row_xml('<row><c r="A1" t="b"><v> \t\ntRuE\n </v></c><c r="B1" t="b"><v> 0 </v></c></row>') == ["TRUE", "FALSE"],
        "XLSX t='b' trims ASCII TRIM_WS and case-folds ASCII true/false/1/0",
    )
    require(
        decode_xlsx_row_xml('<row><c r="A1" t="b"><v>&#xA0;true&#xA0;</v></c><c r="B1" t="b"><v>&#x2003;0&#x2003;</v></c></row>')
        == ["\u00a0true\u00a0", "\u20030\u2003"],
        "XLSX t='b' preserves non-TRIM_WS Unicode whitespace (U+00A0, U+2003) verbatim without boolean coercion",
    )
    require(
        decode_xlsx_row_xml('<row><c r="A1" t="inlineStr"><is><r><t>Visible</t><rPh><t>Hidden</t></rPh></r><rPh><r><t>AlsoHidden</t></r></rPh></is></c></row>')
        == ["Visible"],
        "XLSX t='inlineStr' prunes <rPh> phonetic subtrees at any descendant nesting depth",
    )

    # XLSX strict ASCII integer/column accumulation & XML/DOCX/XLSX DOCTYPE/ENTITY rejection negative controls
    xlsx_vis_tbl = prepare_shared_strings(["Visible"])
    ok_4301_zeros, _, _ = decode_and_admit_xlsx_row_xml(
        f'<row><c r="A1" t="s"><v>{"0" * 4301}</v></c></row>', shared_table=xlsx_vis_tbl
    )
    require(ok_4301_zeros == ["Visible"], "4,301 leading zeros representing valid shared-string index 0 must resolve cleanly")
    for bad_s_idx in ("٠", "０", "0_0", "", "   ", "abc", "-1", "+0", "9" * 4301, "0" * 4301 + "1"):
        assert_semantic_failure(
            lambda v=bad_s_idx: decode_and_admit_xlsx_row_xml(
                f'<row><c r="A1" t="s"><v>{v}</v></c></row>', shared_table=xlsx_vis_tbl
            ),
            f"XLSX shared-string index {bad_s_idx[:20]!r} must fail with malformed: invalid_xml",
            expected_substr="malformed: invalid_xml",
        )
    assert_semantic_failure(
        lambda: decode_and_admit_xlsx_row_xml('<row><c r="A1" t="s"/></row>', shared_table=xlsx_vis_tbl),
        "XLSX t='s' cell missing <v> must fail with malformed: invalid_xml",
        expected_substr="malformed: invalid_xml",
    )
    for bad_col_ref in ("XFE1", "A0", "A1\n", ("A" * 4301) + "1"):
        assert_semantic_failure(
            lambda cref=bad_col_ref: parse_col_1based(cref),
            f"XLSX cell ref {bad_col_ref[:20]!r} must fail cleanly with malformed: invalid_xml",
            expected_substr="malformed: invalid_xml",
        )

    # XML / DOCX / XLSX DOCTYPE & ENTITY prohibition vs comment/CDATA allowance controls
    require(
        decode_xlsx_row_xml('<!-- <!DOCTYPE row [<!ENTITY x "y">]> --><row><c t="inlineStr"><is><t>CommentOk</t></is></c></row>')
        == ["CommentOk"],
        "DOCTYPE/ENTITY text inside XML comment must be allowed",
    )
    require(
        check_xml_depth_1based('<!-- <!DOCTYPE a [<!ENTITY x "y">]> --><a><b/></a>', 64) == 2,
        "check_xml_depth_1based allows declaration-like text inside XML comment",
    )
    for bad_xml_decl in (
        '<!DOCTYPE row><row><c><v>1</v></c></row>',
        '<!DOCTYPE row [<!ENTITY x "Injected">]><row><c t="inlineStr"><is><t>&x;</t></is></c></row>',
        '<!DOCTYPE row [<!ENTITY unused "foo">]><row><c><v>1</v></c></row>',
        '<!DOCTYPE row SYSTEM "file:///etc/passwd"><row><c><v>1</v></c></row>',
    ):
        assert_semantic_failure(
            lambda x=bad_xml_decl: decode_xlsx_row_xml(x),
            f"XLSX helper must reject DOCTYPE/ENTITY declaration: {bad_xml_decl[:36]!r}",
            expected_substr="malformed: invalid_xml",
        )
        assert_semantic_failure(
            lambda x=bad_xml_decl: check_xml_depth_1based(x, 64),
            f"check_xml_depth_1based must reject DOCTYPE/ENTITY declaration: {bad_xml_decl[:36]!r}",
            expected_substr="malformed: invalid_xml",
        )
    assert_semantic_failure(
        lambda: decode_docx_paragraphs_xml(
            '<!DOCTYPE w:p [<!ENTITY x "Injected">]><w:p xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:r><w:t>&x;</w:t></w:r></w:p>'
        ),
        "DOCX helper must reject internal DOCTYPE/ENTITY declaration before expansion",
        expected_substr="malformed: invalid_xml",
    )

    # Tree-capability refusal matrix controls (ADR-0007 v0.2.0: Phase-1 max_input_bytes precedence preserved on Go markdown/html!)
    go_md_not_impl_ok = copy.deepcopy(ex4_rec)
    go_md_not_impl_ok["engine"] = {"name": "docprims", "tree": "go", "version": "0.2.0"}
    go_md_not_impl_ok["format"] = {"family": "text", "kind": "markdown"}
    go_md_not_impl_ok["input_bytes"] = 512
    go_md_not_impl_ok["refusal"] = {"kind": "unsupported", "code": "format_not_implemented_in_tree"}
    go_md_not_impl_ok["security_posture"] = {"state": "uninspected"}
    check_refused_bundle_semantics("go-v02-md-not-impl-ok", go_md_not_impl_ok, ex4_lim)

    go_md_phase1_ok = copy.deepcopy(go_md_not_impl_ok)
    go_md_phase1_ok["input_bytes"] = 2048
    go_md_phase1_ok["refusal"] = {"kind": "limit_exceeded", "code": "max_input_bytes", "budget": 1024}
    check_refused_bundle_semantics("go-v02-md-phase1-max-input-ok", go_md_phase1_ok, ex4_lim)

    go_md_phase1_bypass_bad = copy.deepcopy(go_md_not_impl_ok)
    go_md_phase1_bypass_bad["input_bytes"] = 2048
    assert_semantic_failure(
        lambda: check_refused_bundle_semantics("go-v02-md-phase1-bypass-bad", go_md_phase1_bypass_bad, ex4_lim),
        "Go v0.2.0 format_not_implemented_in_tree must not bypass Phase-1 max_input_bytes",
        expected_substr="violates Phase-1 max_input_bytes precedence",
    )

    for bad_tree, bad_fmt_k, bad_code, substr in (
        ("go", "markdown", "format_disabled", "must be max_input_bytes or format_not_implemented_in_tree"),
        ("go", "html", "invalid_utf8", "must be max_input_bytes or format_not_implemented_in_tree"),
        ("go", "xml", "format_disabled", "unconditionally implements 'xml'"),
        ("go", "xml", "format_not_implemented_in_tree", "unconditionally implements 'xml'"),
        ("rust", "xml", "format_not_implemented_in_tree", "Rust engine v0.2.0 implements 'xml'"),
        ("rust", "markdown", "format_not_implemented_in_tree", "Rust engine v0.2.0 implements 'markdown'"),
    ):
        bad_disp_rec = copy.deepcopy(go_md_not_impl_ok)
        bad_disp_rec["engine"] = {"name": "docprims", "tree": bad_tree, "version": "0.2.0"}
        bad_disp_rec["format"] = {"family": "text", "kind": bad_fmt_k}
        bad_disp_rec["refusal"] = {
            "kind": "malformed" if bad_code == "invalid_utf8" else "unsupported",
            "code": bad_code,
        }
        assert_semantic_failure(
            lambda r=bad_disp_rec: check_refused_bundle_semantics("tree-dispatch-bad", r, ex4_lim),
            f"{bad_tree} v0.2.0 {bad_fmt_k} refusal {bad_code} rejected",
            expected_substr=substr,
        )

    # Positive XLSX truncation edge controls:
    # 1) Mixed shared-reference + inline cell row (`16,383` references to `B*500000` + `1` inline cell `~650KB` > `8,192,100,000` required):
    b500k = "B" * 500_000
    a499k = "A" * 499_000
    mix_cells = [b500k, b500k, b500k, a499k, a499k, a499k]
    mix_text = "\t".join(mix_cells)
    xlsx_mix_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": mix_text,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": mix_text,
                "cells": mix_cells,
                "doc_text_range": {"start_byte": 0, "end_byte": len(mix_text)},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet1.xml", "sheet_index": 0, "sheet_name": "S1", "row_1based": 1},
            }
        ],
    }
    xlsx_mix_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_mix_rec["input_bytes"] = 5_000_000
    xlsx_mix_rec["quality"] = copy.deepcopy(xlsx_mix_doc["quality"])
    xlsx_mix_lim = copy.deepcopy(def_lim)
    xlsx_mix_lim["output_overflow"] = "truncate_partial"
    xlsx_mix_lim["budgets"]["max_archive_entries"] = 5  # type: ignore[index]
    xlsx_mix_lim["budgets"]["max_decoded_stream_bytes"] = 1_000_000  # type: ignore[index]
    xlsx_mix_lim["budgets"]["max_total_decoded_bytes"] = 3_000_000  # type: ignore[index]
    xlsx_mix_lim["budgets"]["max_output_bytes"] = len(mix_text) + 1 + 8_192_100_000 - 1  # type: ignore[index]
    check_ok_bundle_semantics("xlsx-mixed-shared-and-inline-cand-ok", xlsx_mix_rec, xlsx_mix_doc, xlsx_mix_lim)

    # 2) Shared-stream-cap / total-byte breakpoint enumeration positive control (20 distinct 2,250-scalar CJK literals, each referenced
    #    23 times on its own worksheet 1..20, plus admitted 'A' on worksheet 21; entries=25, stream=100000, total=198000, grace=0,
    #    requiring >= 50,500,000 candidate UTF-8 bytes achievable at ~3,800 references to a new 4,450-CJK-scalar shared literal!):
    cjk_blocks_21: list[dict[str, object]] = []
    cjk_texts_21: list[str] = []
    cjk_off = 0
    for s_i in range(20):
        cjk_lit = chr(0x4E00 + s_i) * 2250
        r_cells = [cjk_lit] * 23
        r_txt = "\t".join(r_cells)
        cjk_texts_21.append(r_txt)
        r_b = len(r_txt.encode("utf-8"))
        st = cjk_off if s_i == 0 else cjk_off + 1
        en = st + r_b
        cjk_off = en
        cjk_blocks_21.append(
            {
                "id": f"b{s_i}",
                "kind": "xlsx:row",
                "text": r_txt,
                "cells": r_cells,
                "doc_text_range": {"start_byte": st, "end_byte": en},
                "loc": {"kind": "xlsx:locator", "part": f"xl/worksheets/sheet{s_i + 1}.xml", "sheet_index": s_i, "sheet_name": f"S{s_i + 1}", "row_1based": 1},
            }
        )
    st21 = cjk_off + 1
    en21 = st21 + 1
    cjk_texts_21.append("A")
    cjk_blocks_21.append(
        {
            "id": "b20",
            "kind": "xlsx:row",
            "text": "A",
            "cells": ["A"],
            "doc_text_range": {"start_byte": st21, "end_byte": en21},
            "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet21.xml", "sheet_index": 20, "sheet_name": "S21", "row_1based": 1},
        }
    )
    cjk_full_text = "\n".join(cjk_texts_21)
    cjk_full_u8 = len(cjk_full_text.encode("utf-8"))
    xlsx_cjk_bp_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": cjk_full_text,
        "blocks": cjk_blocks_21,
    }
    xlsx_cjk_bp_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_cjk_bp_rec["input_bytes"] = 300_000
    xlsx_cjk_bp_rec["quality"] = copy.deepcopy(xlsx_cjk_bp_doc["quality"])
    xlsx_cjk_bp_lim = copy.deepcopy(def_lim)
    xlsx_cjk_bp_lim["output_overflow"] = "truncate_partial"
    xlsx_cjk_bp_lim["budgets"]["max_archive_entries"] = 25  # type: ignore[index]
    xlsx_cjk_bp_lim["budgets"]["max_decoded_stream_bytes"] = 100_000  # type: ignore[index]
    xlsx_cjk_bp_lim["budgets"]["max_total_decoded_bytes"] = 198_000  # type: ignore[index]
    xlsx_cjk_bp_lim["budgets"]["decompression_ratio_grace_bytes"] = 0  # type: ignore[index]
    xlsx_cjk_bp_lim["budgets"]["max_output_bytes"] = cjk_full_u8 + 1 + 50_500_000 - 1  # type: ignore[index]
    check_ok_bundle_semantics("xlsx-cjk-shared-cap-breakpoint-ok", xlsx_cjk_bp_rec, xlsx_cjk_bp_doc, xlsx_cjk_bp_lim)

    # 3) Worksheet-transition truncation positive control: sheet1.xml is nearly full (`99,900` inline bytes out of `stream=100,000`)
    #    and sharedStrings.xml is nearly full (`99,900` bytes from two repeated 49,950-byte literals), leaving `< 100` residual bytes
    #    on sheet1.xml, while `max_archive_entries=6` allows opening a fresh subsequent worksheet `sheet2.xml` (`100,000` bytes capacity)
    #    whose first row references the 49,950-byte shared literal `6,000` times (`~300M` UTF-8 bytes > `200M` required)!
    sh_49k0 = "S0_" + ("U" * 49_947)
    sh_49k1 = "S1_" + ("V" * 49_947)
    in_99k = "I0_" + ("W" * 99_800)
    ws1_cells = [sh_49k0, sh_49k0, sh_49k0, sh_49k1, sh_49k1, sh_49k1, in_99k]
    ws1_txt = "\t".join(ws1_cells)
    xlsx_ws_trans_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": ws1_txt,
        "blocks": [
            {
                "id": "b0",
                "kind": "xlsx:row",
                "text": ws1_txt,
                "cells": ws1_cells,
                "doc_text_range": {"start_byte": 0, "end_byte": len(ws1_txt)},
                "loc": {"kind": "xlsx:locator", "part": "xl/worksheets/sheet1.xml", "sheet_index": 0, "sheet_name": "S1", "row_1based": 1},
            }
        ],
    }
    xlsx_ws_trans_rec: dict[str, object] = copy.deepcopy(ex6_rec_full)
    xlsx_ws_trans_rec["input_bytes"] = 500_000
    xlsx_ws_trans_rec["quality"] = copy.deepcopy(xlsx_ws_trans_doc["quality"])
    xlsx_ws_trans_lim = copy.deepcopy(def_lim)
    xlsx_ws_trans_lim["output_overflow"] = "truncate_partial"
    xlsx_ws_trans_lim["budgets"]["max_archive_entries"] = 6  # type: ignore[index]
    xlsx_ws_trans_lim["budgets"]["max_decoded_stream_bytes"] = 100_000  # type: ignore[index]
    xlsx_ws_trans_lim["budgets"]["max_total_decoded_bytes"] = 350_000  # type: ignore[index]
    xlsx_ws_trans_lim["budgets"]["max_output_bytes"] = len(ws1_txt) + 1 + 200_000_000  # type: ignore[index]
    check_ok_bundle_semantics("xlsx-subsequent-worksheet-transition-trunc-ok", xlsx_ws_trans_rec, xlsx_ws_trans_doc, xlsx_ws_trans_lim)

    # 4) Linear-scaling HTML5 tree-construction, Noah's Ark, foster-parenting, and rawtext/RCDATA/script end-tag controls:
    require(
        extract_and_admit_html_v0("<b><span><p>X</b>", max_object_depth=4) == ([("html:paragraph", "X")], False),
        "adoption-agency finalized DOM depth (4) preserved without premature construction-depth abort",
    )
    t_scale_start = time.monotonic()
    for deep_html in (
        "<div>" * 8000,
        "<b>" * 8000,
        "".join(f"<b k={i}>" for i in range(8000)),
        "".join(f"<b k={i}>" for i in range(4000)) + ("</i>" * 4000),
        "".join(f"<b k={i}>" for i in range(4000)) + "<p>X" + ("</b>" * 4000),
        "<p><button>" + ("<div>" * 8000),
        ("<div>" * 8000) + ("<b><p>X</b></p>" * 8000),
        ("<div>" * 8000) + ("<select></select>" * 8000),
        "<svg>" + ("<g>" * 8000) + ("</x>" * 8000),
        "<b>" + "".join(f"<i k={j}>" for j in range(4000)) + "<table>" + ("</b>" * 4000),
    ):
        assert_semantic_failure(
            lambda h=deep_html: extract_and_admit_html_v0(
                h,
                max_object_depth=64,
                max_blocks=0,
                max_output_bytes=0,
                overflow_policy="truncate_partial",
            ),
            f"deep HTML ({deep_html[:20]!r}...) refuses max_object_depth=64 linearly even under zero output caps",
            expected_substr="limit_exceeded: max_object_depth",
        )
    # Formatting-reconstruction node-growth controls (linear O(N) nodes before depth refusal + frameset/adoption-agency preservation):
    for rec_n in (100, 200, 400):
        rec_html = "<p>" + "".join(f"<b k={i}>" for i in range(rec_n)) + "X</p>" + ("<p>X</p>" * rec_n)
        rec_p = Html5DocumentParser(max_object_depth=64)
        assert_semantic_failure(
            lambda p=rec_p, h=rec_html: p.parse(h),
            f"formatting reconstruction N={rec_n} refuses max_object_depth=64 before quadratic node growth",
            expected_substr="limit_exceeded: max_object_depth",
        )
        require(
            rec_p._next_id <= rec_n + 16,
            f"formatting reconstruction N={rec_n} allocated too many nodes ({rec_p._next_id} > {rec_n + 16})",
        )
    require(
        extract_and_admit_html_v0(("<div>" * 65) + ("</div>" * 65) + "<frameset></frameset>", max_object_depth=64) == ([], False),
        "<frameset> replacing <body> resets body depth doom and succeeds at depth 2",
    )
    require(
        extract_and_admit_html_v0("<b>" + ("<span>" * 60) + "<div><p>X</b>", max_object_depth=64) == ([("html:paragraph", "X")], False),
        "adoption agency lifting <div>+<p> from 60 <span>s succeeds at finalized depth 63",
    )
    # Per-tag Noah's Ark eviction and distinct-tag closing O(1) doubly-linked list controls (with <frameset> finalized depth 2):
    require(
        extract_and_admit_html_v0(
            "".join(f"<b x={i}>" for i in range(4000)) + ("<b>" * 4000) + "<frameset></frameset>",
            max_object_depth=64,
        )
        == ([], False),
        "4,000 distinct <b x=i> followed by 4,000 Noah's Ark <b> evictions + <frameset> runs in O(N) time",
    )
    require(
        extract_and_admit_html_v0(
            "".join(f"<b x={i}>" for i in range(4000)) + ("</b>" * 4000) + "<frameset></frameset>",
            max_object_depth=64,
        )
        == ([], False),
        "4,000 distinct <b x=i> followed by 4,000 </b> closes + <frameset> runs in O(N) time",
    )
    require(
        extract_and_admit_html_v0(("<a>" * 8000) + "<p>Done</p>", max_object_depth=64) == ([("html:paragraph", "Done")], False),
        "8,000 unclosed <a> tags close siblings via adoption agency at depth 3 in linear time",
    )
    foster_8k_leaves, foster_8k_tr = extract_and_admit_html_v0(
        "<table>" + ("<p>X</p>" * 4000) + "</table>",
        max_object_depth=64,
        max_blocks=5,
        max_output_bytes=1024,
        overflow_policy="truncate_partial",
    )
    require(
        foster_8k_leaves == [("html:paragraph", "X")] * 5 and foster_8k_tr is True,
        "4,000 foster-parented <p> blocks construct and admit linearly",
    )
    for raw_t in ("script", "style", "noscript"):
        long_raw_html = f"<{raw_t}></" + ("a" * 32000) + f"></{raw_t}><p>Ok</p>"
        require(
            extract_and_admit_html_v0(long_raw_html, max_object_depth=64) == ([("html:paragraph", "Ok")], False),
            f"<{raw_t}> with 32KB false end tag scans linearly and emits trailing paragraph",
        )
        require(
            extract_and_admit_html_v0(
                long_raw_html,
                max_object_depth=64,
                max_blocks=0,
                max_output_bytes=0,
                overflow_policy="truncate_partial",
            )
            == ([], True),
            f"<{raw_t}> with 32KB false end tag truncates cleanly under zero output caps",
        )
    long_ta = "</" + ("a" * 32000) + ">"
    require(
        extract_and_admit_html_v0(f"<p><textarea>{long_ta}</textarea></p>", max_object_depth=64)
        == ([("html:paragraph", long_ta)], False),
        "<textarea> RCDATA with 32KB false end tag preserves literal content linearly",
    )
    t_scale_elapsed = time.monotonic() - t_scale_start
    require(
        t_scale_elapsed < 10.0,
        f"HTML5 linear-scaling suite took too long ({t_scale_elapsed:.3f}s >= 10.0s)",
    )

    # 5) Refused-bundle input_bytes framing & phase-feasibility controls:
    ref_base_lim = copy.deepcopy(def_lim)
    for r_fam, r_knd, r_in_b, r_kind, r_code, r_post, r_bud_ovr, r_substr in (
        ("text", "html", 0, "limit_exceeded", "max_object_depth", {"state": "unencrypted"}, None, "html max_object_depth=64 refusal requires input_bytes >= 174"),
        ("text", "html", 10, "limit_exceeded", "max_object_depth", {"state": "unencrypted"}, {"max_object_depth": 5}, "html max_object_depth=5 refusal requires input_bytes >= 11"),
        ("text", "html", 173, "limit_exceeded", "max_object_depth", {"state": "unencrypted"}, None, "html max_object_depth=64 refusal requires input_bytes >= 174"),
        ("text", "html", 0, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 0}, "html max_blocks=0 refusal requires input_bytes >= 4"),
        ("text", "html", 0, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_output_bytes": 0}, "html max_output_bytes=0 refusal requires input_bytes >= 4"),
        ("text", "html", 0, "malformed", "invalid_utf8", {"state": "uninspected"}, None, "invalid_utf8 refusal impossible on 0-byte input"),
        ("text", "markdown", 0, "limit_exceeded", "max_object_depth", {"state": "unencrypted"}, None, "markdown max_object_depth=64 refusal requires input_bytes >= 64"),
        ("text", "markdown", 0, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 0}, "markdown max_blocks=0 refusal requires input_bytes >= 1"),
        ("text", "markdown", 0, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_output_bytes": 0}, "markdown max_output_bytes=0 refusal requires input_bytes >= 1"),
        ("text", "markdown", 0, "malformed", "invalid_utf8", {"state": "uninspected"}, None, "invalid_utf8 refusal impossible on 0-byte input"),
        ("text", "xml", 0, "limit_exceeded", "max_object_depth", {"state": "unencrypted"}, {"max_object_depth": 1}, "xml max_object_depth=1 refusal requires input_bytes >= 6"),
        ("text", "xml", 0, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 0}, "xml max_blocks=0 refusal requires input_bytes >= 7"),
        ("text", "xml", 0, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_output_bytes": 0}, "xml max_output_bytes=0 refusal requires input_bytes >= 7"),
        ("pdf", "pdf", 0, "limit_exceeded", "max_objects", {"state": "uninspected"}, None, "impossible with input_bytes=0 (< 8 bytes fails invalid_pdf_header)"),
        ("pdf", "pdf", 7, "malformed", "invalid_pdf_xref", {"state": "uninspected"}, None, "impossible with input_bytes=7 (< 8 bytes fails invalid_pdf_header)"),
        ("pdf", "pdf", 100, "limit_exceeded", "max_recovery_scan_bytes", {"state": "uninspected"}, None, "pdf max_recovery_scan_bytes refusal requires input_bytes (100) > budget"),
        ("ooxml", "docx", 7, "encrypted", "encrypted_archive", {"state": "encrypted", "handler": "ooxml-cfb"}, None, "requires input_bytes >= 8"),
        ("ooxml", "docx", 50, "encrypted", "encrypted_archive", {"state": "encrypted", "handler": "zip-crypto"}, None, "requires input_bytes >= 98"),
        ("ooxml", "docx", 10, "malformed", "missing_required_part", {"state": "unencrypted"}, None, "requires input_bytes >= 22"),
        ("ooxml", "docx", 60, "limit_exceeded", "max_archive_entries", {"state": "unencrypted"}, {"max_archive_entries": 1}, "requires input_bytes >= 114"),
    ):
        r_lim_t = copy.deepcopy(ref_base_lim)
        if r_bud_ovr:
            for bk, bv in r_bud_ovr.items():
                r_lim_t["budgets"][bk] = bv  # type: ignore[index]
        r_rec_t = copy.deepcopy(ex4_rec)
        r_rec_t["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
        r_rec_t["format"] = {"family": r_fam, "kind": r_knd}
        r_rec_t["input_bytes"] = r_in_b
        r_rec_t["security_posture"] = copy.deepcopy(r_post)
        if r_kind == "limit_exceeded":
            r_rec_t["refusal"] = {"kind": "limit_exceeded", "code": r_code, "budget": r_lim_t["budgets"][r_code]}  # type: ignore[index]
        else:
            r_rec_t["refusal"] = {"kind": r_kind, "code": r_code}
        assert_semantic_failure(
            lambda rc=r_rec_t, lm=r_lim_t: check_refused_bundle_semantics("refused-len-bad", rc, lm),
            f"undersized refused {r_knd} {r_code} (input_bytes={r_in_b}) rejected",
            expected_substr=r_substr,
        )

    # Boundary positive refused-bundle controls (0-byte HTML at max_object_depth=1, 0-byte XML invalid_xml, 7-byte PDF invalid_pdf_header, 10-byte DOCX invalid_zip):
    html_d1_lim = copy.deepcopy(ref_base_lim)
    html_d1_lim["budgets"]["max_object_depth"] = 1  # type: ignore[index]
    html_d1_rec = copy.deepcopy(ex4_rec)
    html_d1_rec["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
    html_d1_rec["format"] = {"family": "text", "kind": "html"}
    html_d1_rec["input_bytes"] = 0
    html_d1_rec["security_posture"] = {"state": "unencrypted"}
    html_d1_rec["refusal"] = {"kind": "limit_exceeded", "code": "max_object_depth", "budget": 1}
    check_refused_bundle_semantics("html-0byte-depth1-ok", html_d1_rec, html_d1_lim)

    xml_0_inv_rec = copy.deepcopy(html_d1_rec)
    xml_0_inv_rec["format"] = {"family": "text", "kind": "xml"}
    xml_0_inv_rec["refusal"] = {"kind": "malformed", "code": "invalid_xml"}
    check_refused_bundle_semantics("xml-0byte-invalid-xml-ok", xml_0_inv_rec, ref_base_lim)

    pdf_7_hdr_rec = copy.deepcopy(html_d1_rec)
    pdf_7_hdr_rec["format"] = {"family": "pdf", "kind": "pdf"}
    pdf_7_hdr_rec["input_bytes"] = 7
    pdf_7_hdr_rec["security_posture"] = {"state": "uninspected"}
    pdf_7_hdr_rec["refusal"] = {"kind": "malformed", "code": "invalid_pdf_header"}
    check_refused_bundle_semantics("pdf-7byte-invalid-header-ok", pdf_7_hdr_rec, ref_base_lim)

    docx_10_zip_rec = copy.deepcopy(html_d1_rec)
    docx_10_zip_rec["format"] = {"family": "ooxml", "kind": "docx"}
    docx_10_zip_rec["input_bytes"] = 10
    docx_10_zip_rec["security_posture"] = {"state": "uninspected"}
    docx_10_zip_rec["refusal"] = {"kind": "malformed", "code": "invalid_zip"}
    check_refused_bundle_semantics("docx-10byte-invalid-zip-ok", docx_10_zip_rec, ref_base_lim)

    # Implicit table/tbody/tr HTML depth-refusal boundary positives ('<table><td>' = 11 bytes @ depth 6; 174/176/188 bytes @ depth 65):
    for h_d_witness, h_d_bud in (
        ("<table><td>", 5),
        ("<table><th>", 5),
        (("<table><td>" * 15) + "<b><b><b>", 64),
        ("<table><td>" * 16, 64),
        ("<table><td>" + ("<b>" * 59), 64),
    ):
        assert_semantic_failure(
            lambda w=h_d_witness, db=h_d_bud: extract_and_admit_html_v0(w, max_object_depth=db),
            f"HTML witness ({len(h_d_witness)} bytes) genuinely refuses max_object_depth={h_d_bud}",
            expected_substr="limit_exceeded: max_object_depth",
        )
        hw_lim = copy.deepcopy(ref_base_lim)
        hw_lim["budgets"]["max_object_depth"] = h_d_bud  # type: ignore[index]
        hw_rec = copy.deepcopy(html_d1_rec)
        hw_rec["input_bytes"] = len(h_d_witness.encode("utf-8"))
        hw_rec["refusal"] = {"kind": "limit_exceeded", "code": "max_object_depth", "budget": h_d_bud}
        check_refused_bundle_semantics(f"html-implicit-table-depth-{h_d_bud}-{len(h_d_witness)}b-ok", hw_rec, hw_lim)

    # Cross-budget prerequisite & precedence refused-bundle negative controls across all 7 formats:
    for cb_fam, cb_knd, cb_in_b, cb_kind, cb_code, cb_post, cb_ovr, cb_msg in (
        # max_output_bytes impossible when max_blocks refuses first (0 on non-paginated, 0/1 on paginated):
        ("text", "html", 10, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_blocks": 0, "max_output_bytes": 0}, "requires max_blocks >= 1"),
        ("text", "markdown", 10, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_blocks": 0, "max_output_bytes": 0}, "requires max_blocks >= 1"),
        ("text", "xml", 10, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_blocks": 0, "max_output_bytes": 0}, "requires max_blocks >= 1"),
        ("ooxml", "docx", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_blocks": 0, "max_output_bytes": 0}, "requires max_blocks >= 1"),
        ("ooxml", "xlsx", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_blocks": 0, "max_output_bytes": 0}, "requires max_blocks >= 1"),
        ("ooxml", "pptx", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_blocks": 1, "max_output_bytes": 0}, "requires max_blocks >= 2"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_blocks": 1, "max_output_bytes": 0}, "requires max_blocks >= 2"),
        # max_blocks impossible when max_output_bytes=0 refuses first on leaf #1:
        ("text", "html", 20, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 1, "max_output_bytes": 0}, "impossible with max_output_bytes=0"),
        ("text", "markdown", 20, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 1, "max_output_bytes": 0}, "impossible with max_output_bytes=0"),
        ("text", "xml", 20, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 1, "max_output_bytes": 0}, "impossible with max_output_bytes=0"),
        ("ooxml", "docx", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 1, "max_output_bytes": 0}, "impossible with max_output_bytes=0"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 2, "max_output_bytes": 0}, "impossible with max_output_bytes=0"),
        # max_pages=0 blocks all intra-page Phase-5 refusals on PDF and PPTX:
        ("pdf", "pdf", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_pages": 0, "max_output_bytes": 0}, "impossible with max_pages=0"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_pages": 0, "max_blocks": 0}, "impossible with max_pages=0"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_xobject_depth", {"state": "unencrypted"}, {"max_pages": 0}, "impossible with max_pages=0"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_content_operators", {"state": "unencrypted"}, {"max_pages": 0}, "impossible with max_pages=0"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_positioned_glyphs", {"state": "unencrypted"}, {"max_pages": 0}, "impossible with max_pages=0"),
        ("pdf", "pdf", 500, "unsupported", "unsupported_pdf_writing_mode", {"state": "unencrypted"}, {"max_pages": 0}, "impossible with max_pages=0"),
        ("pdf", "pdf", 500, "malformed", "invalid_cmap", {"state": "unencrypted"}, {"max_pages": 0}, "impossible with max_pages=0"),
        ("pdf", "pdf", 500, "malformed", "coordinate_overflow", {"state": "unencrypted"}, {"max_pages": 0}, "impossible with max_pages=0"),
        ("ooxml", "pptx", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_pages": 0, "max_blocks": 0}, "impossible with max_pages=0"),
        ("ooxml", "pptx", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_pages": 0, "max_output_bytes": 0}, "impossible with max_pages=0"),
        # HTML output/block refusals impossible when max_object_depth < 3 (whole-tree depth check runs first):
        ("text", "html", 20, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_object_depth": 1, "max_blocks": 0}, "requires max_object_depth >= 3"),
        ("text", "html", 20, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_object_depth": 2, "max_output_bytes": 0}, "requires max_object_depth >= 3"),
        # XML max_blocks >= 1 impossible at max_object_depth=1:
        ("text", "xml", 20, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_object_depth": 1, "max_blocks": 1}, "requires max_object_depth >= 2"),
        # PDF Phase-5 refusals impossible with insufficient max_objects / max_object_depth / operators / glyphs:
        ("pdf", "pdf", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_objects": 1, "max_output_bytes": 0}, "requires max_objects >= 3"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_pages", {"state": "unencrypted"}, {"max_pages": 2, "max_objects": 4}, "requires max_objects >= 5"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_object_depth": 1, "max_output_bytes": 0}, "requires max_object_depth >= 2"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_content_operators": 1, "max_output_bytes": 0}, "requires max_content_operators >= 2"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_positioned_glyphs": 1, "max_output_bytes": 128}, "impossible with max_positioned_glyphs=1"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 4, "max_output_bytes": 3, "max_objects": 3}, "feasible text pages requires max_output_bytes >= 5"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 4, "max_output_bytes": 3, "max_content_operators": 2}, "feasible text pages requires max_output_bytes >= 5"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 4, "max_positioned_glyphs": 3, "max_objects": 3}, "feasible text pages requires max_positioned_glyphs >= 4"),
        # OOXML archive-entry, depth, and stream-vs-total precedence prerequisites:
        ("ooxml", "docx", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_archive_entries": 1, "max_output_bytes": 0}, "requires max_archive_entries >= 2"),
        ("ooxml", "xlsx", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_archive_entries": 3, "max_output_bytes": 0}, "requires max_archive_entries >= 4"),
        ("ooxml", "pptx", 500, "limit_exceeded", "max_pages", {"state": "unencrypted"}, {"max_archive_entries": 2, "max_pages": 0}, "requires max_archive_entries >= 3"),
        ("ooxml", "pptx", 500, "limit_exceeded", "max_pages", {"state": "unencrypted"}, {"max_archive_entries": 3, "max_pages": 1}, "requires max_archive_entries >= 4"),
        ("ooxml", "pptx", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_blocks": 4, "max_output_bytes": 3, "max_total_decoded_bytes": 90}, "infeasible under joint page/stream/total/output budgets"),
        ("ooxml", "docx", 500, "limit_exceeded", "max_output_bytes", {"state": "unencrypted"}, {"max_object_depth": 3, "max_output_bytes": 0}, "requires max_object_depth >= 4"),
        ("ooxml", "xlsx", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_object_depth": 4, "max_blocks": 0}, "requires max_object_depth >= 5"),
        ("ooxml", "pptx", 500, "limit_exceeded", "max_blocks", {"state": "unencrypted"}, {"max_object_depth": 4, "max_blocks": 0}, "requires max_object_depth >= 5"),
        ("ooxml", "docx", 500, "limit_exceeded", "max_decoded_stream_bytes", {"state": "unencrypted"}, {"max_decoded_stream_bytes": 100, "max_total_decoded_bytes": 50}, "total cap fires first"),
        ("pdf", "pdf", 500, "limit_exceeded", "max_decoded_stream_bytes", {"state": "unencrypted"}, {"max_decoded_stream_bytes": 100, "max_total_decoded_bytes": 50}, "total cap fires first"),
    ):
        cb_lim = copy.deepcopy(ref_base_lim)
        for bk, bv in cb_ovr.items():
            cb_lim["budgets"][bk] = bv  # type: ignore[index]
        cb_rec = copy.deepcopy(ex4_rec)
        cb_rec["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
        cb_rec["format"] = {"family": cb_fam, "kind": cb_knd}
        cb_rec["input_bytes"] = cb_in_b
        cb_rec["security_posture"] = copy.deepcopy(cb_post)
        if cb_kind == "limit_exceeded":
            cb_rec["refusal"] = {"kind": "limit_exceeded", "code": cb_code, "budget": cb_lim["budgets"][cb_code]}  # type: ignore[index]
        else:
            cb_rec["refusal"] = {"kind": cb_kind, "code": cb_code}
        assert_semantic_failure(
            lambda rc=cb_rec, lm=cb_lim: check_refused_bundle_semantics("cross-budget-bad", rc, lm),
            f"contradictory {cb_knd} {cb_code} refusal ({cb_ovr}) rejected",
            expected_substr=cb_msg,
        )

    # PPTX max_pages=0 boundary positives (3 archive entries: [Content_Types].xml, presentation.xml, presentation.xml.rels; slide 1 unopened):
    pptx_mp0_ref_lim = copy.deepcopy(ref_base_lim)
    pptx_mp0_ref_lim["budgets"]["max_pages"] = 0  # type: ignore[index]
    pptx_mp0_ref_lim["budgets"]["max_archive_entries"] = 3  # type: ignore[index]
    pptx_mp0_ref_rec = copy.deepcopy(ex4_rec)
    pptx_mp0_ref_rec["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
    pptx_mp0_ref_rec["format"] = {"family": "ooxml", "kind": "pptx"}
    pptx_mp0_ref_rec["input_bytes"] = 500
    pptx_mp0_ref_rec["security_posture"] = {"state": "unencrypted"}
    pptx_mp0_ref_rec["refusal"] = {"kind": "limit_exceeded", "code": "max_pages", "budget": 0}
    check_refused_bundle_semantics("pptx-maxpages0-entries3-refuse-ok", pptx_mp0_ref_rec, pptx_mp0_ref_lim)

    pptx_mp0_tr_lim = copy.deepcopy(pptx_mp0_ref_lim)
    pptx_mp0_tr_lim["output_overflow"] = "truncate_partial"
    pptx_mp0_tr_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": "",
        "pages": [],
        "blocks": [],
    }
    pptx_mp0_tr_rec = copy.deepcopy(pptx_100_pics_rec)
    pptx_mp0_tr_rec["format"] = {"family": "ooxml", "kind": "pptx"}
    pptx_mp0_tr_rec["input_bytes"] = 500
    pptx_mp0_tr_rec["quality"] = copy.deepcopy(pptx_mp0_tr_doc["quality"])
    pptx_mp0_tr_cov = copy.deepcopy(pptx_100_pics_cov)
    pptx_mp0_tr_cov["coverage_state"] = "partial"
    pptx_mp0_tr_cov["subject"] = {"subject_uri": "urn:docprims:receipt:" + ("ef" * 32)}
    pptx_mp0_tr_cov["claims"] = [
        {"scope": {"prefix": "pages"}, "basis": "confirmed", "method": "enumerated", "volume": {"unit": "pages_enumerated", "observed": 0, "expected": 1}}
    ]
    pptx_mp0_tr_cov["gaps"] = [{"code": "limit_truncated", "scope": {"prefix": "pages"}}]
    check_ok_bundle_semantics(
        "pptx-maxpages0-entries3-trunc-ok",
        pptx_mp0_tr_rec,
        pptx_mp0_tr_doc,
        pptx_mp0_tr_lim,
        cov=pptx_mp0_tr_cov,
        expected_subject_uri="urn:docprims:receipt:" + ("ef" * 32),
    )
    pptx_mp0_tr_e2_lim = copy.deepcopy(pptx_mp0_tr_lim)
    pptx_mp0_tr_e2_lim["budgets"]["max_archive_entries"] = 2  # type: ignore[index]
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics(
            "pptx-maxpages0-entries2-trunc-bad",
            pptx_mp0_tr_rec,
            pptx_mp0_tr_doc,
            pptx_mp0_tr_e2_lim,
            cov=pptx_mp0_tr_cov,
            expected_subject_uri="urn:docprims:receipt:" + ("ef" * 32),
        ),
        "PPTX max_pages=0 truncate_partial still requires >= 3 mandatory archive entries",
        expected_substr="requires max_archive_entries >= 3",
    )

    # Multi-worksheet XLSX max_blocks feasibility under joint stream, total, archive-entry, and decompression-grace budgets:
    for x_lbl, x_in_b, x_ovr in (
        (
            "xlsx-split-2ws-51-50-grace2000-ok",
            1380,
            {
                "max_blocks": 100,
                "max_output_bytes": 199,
                "max_archive_entries": 5,
                "max_decoded_stream_bytes": 10_000,
                "max_decompression_ratio": 1,
                "decompression_ratio_grace_bytes": 2_000,
            },
        ),
        (
            "xlsx-split-3ws-1000each-grace40000-ok",
            1825,
            {
                "max_blocks": 2999,
                "max_output_bytes": 5997,
                "max_archive_entries": 6,
                "max_decoded_stream_bytes": 1_000_000,
                "max_total_decoded_bytes": 100_000,
                "max_decompression_ratio": 1,
                "decompression_ratio_grace_bytes": 40_000,
            },
        ),
        (
            "xlsx-unbalanced-2ws-5-3-over-grace-ok",
            167,
            {
                "max_blocks": 7,
                "max_output_bytes": 13,
                "max_archive_entries": 5,
                "max_decoded_stream_bytes": 200,
                "max_total_decoded_bytes": 1_000,
                "max_decompression_ratio": 1,
                "decompression_ratio_grace_bytes": 118,
            },
        ),
    ):
        x_mw_lim = copy.deepcopy(ref_base_lim)
        for bk, bv in x_ovr.items():
            x_mw_lim["budgets"][bk] = bv  # type: ignore[index]
        x_mw_rec = copy.deepcopy(ex4_rec)
        x_mw_rec["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
        x_mw_rec["format"] = {"family": "ooxml", "kind": "xlsx"}
        x_mw_rec["input_bytes"] = x_in_b
        x_mw_rec["security_posture"] = {"state": "unencrypted"}
        x_mw_rec["refusal"] = {"kind": "limit_exceeded", "code": "max_blocks", "budget": x_mw_lim["budgets"]["max_blocks"]}  # type: ignore[index]
        check_refused_bundle_semantics(x_lbl, x_mw_rec, x_mw_lim)

    for x_bad_lbl, x_bad_in_b, x_bad_ovr, x_bad_msg in (
        (
            "xlsx-1ws-2641b-exceeds-grace2000-entries4",
            1380,
            {
                "max_blocks": 100,
                "max_output_bytes": 199,
                "max_archive_entries": 4,
                "max_decoded_stream_bytes": 10_000,
                "max_decompression_ratio": 1,
                "decompression_ratio_grace_bytes": 2_000,
            },
            "requires max_archive_entries >= 5",
        ),
        (
            "xlsx-2ws-3075rows-exceeds-grace40000-entries5",
            1825,
            {
                "max_blocks": 3074,
                "max_output_bytes": 6147,
                "max_archive_entries": 5,
                "max_decoded_stream_bytes": 1_000_000,
                "max_total_decoded_bytes": 100_000,
                "max_decompression_ratio": 1,
                "decompression_ratio_grace_bytes": 40_000,
            },
            "requires max_archive_entries >= 6",
        ),
        (
            "xlsx-unbalanced-2ws-over-grace-ratio-shortfall",
            166,
            {
                "max_blocks": 7,
                "max_output_bytes": 13,
                "max_archive_entries": 5,
                "max_decoded_stream_bytes": 200,
                "max_total_decoded_bytes": 1_000,
                "max_decompression_ratio": 1,
                "decompression_ratio_grace_bytes": 118,
            },
            "over-grace decoded streams (238) exceed archive compressed ratio capacity (144)",
        ),
    ):
        x_bad_lim = copy.deepcopy(ref_base_lim)
        for bk, bv in x_bad_ovr.items():
            x_bad_lim["budgets"][bk] = bv  # type: ignore[index]
        x_bad_rec = copy.deepcopy(ex4_rec)
        x_bad_rec["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
        x_bad_rec["format"] = {"family": "ooxml", "kind": "xlsx"}
        x_bad_rec["input_bytes"] = x_bad_in_b
        x_bad_rec["security_posture"] = {"state": "unencrypted"}
        x_bad_rec["refusal"] = {"kind": "limit_exceeded", "code": "max_blocks", "budget": x_bad_lim["budgets"]["max_blocks"]}  # type: ignore[index]
        assert_semantic_failure(
            lambda rc=x_bad_rec, lm=x_bad_lim, lb=x_bad_lbl: check_refused_bundle_semantics(lb, rc, lm),
            f"infeasible multi-worksheet XLSX max_blocks ({x_bad_lbl}) rejected",
            expected_substr=x_bad_msg,
        )

    # 6) HTML & Markdown block-syntax minimum input_bytes and truncation feasibility controls:
    for h_kind, min_b in (
        ("html:paragraph", 4),
        ("html:heading", 5),
        ("html:list_item", 5),
        ("html:code", 6),
        ("html:blockquote", 13),
    ):
        h_blk: dict[str, object] = {
            "id": "b0",
            "kind": h_kind,
            "text": "A",
            "doc_text_range": {"start_byte": 0, "end_byte": 1},
            "loc": {"kind": "text:locator", "index": 0},
        }
        if h_kind == "html:heading":
            h_blk["heading_level"] = 1
        h_doc_syn: dict[str, object] = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": "A",
            "blocks": [h_blk],
        }
        h_rec_syn = copy.deepcopy(ex7_rec)
        h_rec_syn["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
        h_rec_syn["format"] = {"family": "text", "kind": "html"}
        h_rec_syn["quality"] = copy.deepcopy(h_doc_syn["quality"])
        h_rec_syn["input_bytes"] = min_b
        check_ok_bundle_semantics(f"{h_kind}-min-bytes-ok", h_rec_syn, h_doc_syn, def_lim)
        h_rec_bad = copy.deepcopy(h_rec_syn)
        h_rec_bad["input_bytes"] = min_b - 1
        assert_semantic_failure(
            lambda rc=h_rec_bad, dc=h_doc_syn: check_ok_bundle_semantics("html-syn-too-small", rc, dc, def_lim),
            f"{h_kind} with input_bytes={min_b - 1} (< {min_b}) rejected",
            expected_substr=f"html requires input_bytes >= {min_b}",
        )

    # Empty limit_truncated HTML requires >= 4 raw bytes (e.g. "<p>A"):
    h_empty_tr_doc: dict[str, object] = {
        "capabilities": ["contract: docprims-extraction/v0"],
        "quality": {"status": "partial", "reasons": ["limit_truncated"]},
        "text": "",
        "blocks": [],
    }
    h_empty_tr_lim = copy.deepcopy(def_lim)
    h_empty_tr_lim["output_overflow"] = "truncate_partial"
    h_empty_tr_lim["budgets"]["max_output_bytes"] = 0  # type: ignore[index]
    h_empty_tr_rec = copy.deepcopy(ex7_rec)
    h_empty_tr_rec["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
    h_empty_tr_rec["format"] = {"family": "text", "kind": "html"}
    h_empty_tr_rec["quality"] = copy.deepcopy(h_empty_tr_doc["quality"])
    h_empty_tr_rec["input_bytes"] = 4
    check_ok_bundle_semantics("html-empty-trunc-4bytes-ok", h_empty_tr_rec, h_empty_tr_doc, h_empty_tr_lim)
    for bad_h_tr_b in (0, 3):
        h_tr_bad = copy.deepcopy(h_empty_tr_rec)
        h_tr_bad["input_bytes"] = bad_h_tr_b
        assert_semantic_failure(
            lambda rc=h_tr_bad: check_ok_bundle_semantics("html-empty-trunc-too-small", rc, h_empty_tr_doc, h_empty_tr_lim),
            f"empty limit_truncated HTML with input_bytes={bad_h_tr_b} (< 4) rejected",
            expected_substr="html requires input_bytes >= 4",
        )

    for m_kind, min_mb in (
        ("markdown:paragraph", 1),
        ("markdown:code", 2),
        ("markdown:heading", 3),
        ("markdown:list_item", 3),
    ):
        m_blk: dict[str, object] = {
            "id": "b0",
            "kind": m_kind,
            "text": "A",
            "doc_text_range": {"start_byte": 0, "end_byte": 1},
            "loc": {"kind": "text:locator", "index": 0},
        }
        if m_kind == "markdown:heading":
            m_blk["heading_level"] = 1
        m_doc_syn: dict[str, object] = {
            "capabilities": ["contract: docprims-extraction/v0"],
            "quality": {"status": "complete", "reasons": []},
            "text": "A",
            "blocks": [m_blk],
        }
        m_rec_syn = copy.deepcopy(ex7_rec)
        m_rec_syn["engine"] = {"name": "docprims", "tree": "rust", "version": "0.2.0"}
        m_rec_syn["format"] = {"family": "text", "kind": "markdown"}
        m_rec_syn["quality"] = copy.deepcopy(m_doc_syn["quality"])
        m_rec_syn["input_bytes"] = min_mb
        check_ok_bundle_semantics(f"{m_kind}-min-bytes-ok", m_rec_syn, m_doc_syn, def_lim)
        m_rec_bad = copy.deepcopy(m_rec_syn)
        m_rec_bad["input_bytes"] = min_mb - 1
        assert_semantic_failure(
            lambda rc=m_rec_bad, dc=m_doc_syn: check_ok_bundle_semantics("md-syn-too-small", rc, dc, def_lim),
            f"{m_kind} with input_bytes={min_mb - 1} (< {min_mb}) rejected",
            expected_substr=f"markdown requires input_bytes >= {min_mb}",
        )

    md_empty_tr_rec = copy.deepcopy(h_empty_tr_rec)
    md_empty_tr_rec["format"] = {"family": "text", "kind": "markdown"}
    md_empty_tr_rec["input_bytes"] = 0
    assert_semantic_failure(
        lambda: check_ok_bundle_semantics("md-empty-trunc-0bytes-bad", md_empty_tr_rec, h_empty_tr_doc, h_empty_tr_lim),
        "empty limit_truncated Markdown with input_bytes=0 rejected",
        expected_substr="markdown requires input_bytes >= 1",
    )

    # 7) Namespaced SpreadsheetML (<row xmlns="..."> and <s:row xmlns:s="...">) decoding & pre-materialization controls:
    ns_shared = prepare_shared_strings(["SharedVal", "BigShared_" + ("Z" * 100)])
    default_ns_row = (
        f'<row xmlns="{SPREADSHEETML_NS}" r="1">'
        '<c r="A1" t="inlineStr"><is><r><t>Vis</t></r><rPh><t>Ruby</t></rPh><ext><rPh><t>DeepRuby</t></rPh></ext></is></c>'
        '<c r="B1" t="b"><v> 1 </v></c>'
        '<c r="C1" t="s"><v>0</v></c>'
        '<c r="D1"><v>42</v></c>'
        "</row>"
    )
    prefix_ns_row = (
        f'<s:row xmlns:s="{SPREADSHEETML_NS}" r="1">'
        '<s:c r="A1" t="inlineStr"><s:is><s:t>Vis</s:t><s:rPh><s:t>Ruby</s:t></s:rPh></s:is></s:c>'
        '<s:c r="B1" t="b"><s:v>true</s:v></s:c>'
        '<s:c r="C1" t="s"><s:v>0</s:v></s:c>'
        '<s:c r="D1"><s:v>42</s:v></s:c>'
        "</s:row>"
    )
    for ns_lbl, ns_xml in (("default-ns", default_ns_row), ("prefix-ns", prefix_ns_row)):
        require(
            decode_and_admit_xlsx_row_xml(ns_xml, shared_table=ns_shared) == (["Vis", "TRUE", "SharedVal", "42"], False, 9),
            f"{ns_lbl} SpreadsheetML <row> decodes inlineStr (pruning rPh), boolean, shared string, and numeric cells",
        )
    ns_big_row = f'<s:row xmlns:s="{SPREADSHEETML_NS}"><s:c r="A1" t="s"><s:v>1</s:v></s:c></s:row>'
    assert_semantic_failure(
        lambda: decode_and_admit_xlsx_row_xml(ns_big_row, shared_table=ns_shared, max_output_bytes=20, overflow_policy="refuse"),
        "namespaced SpreadsheetML shared-string overflow refuses pre-materialization",
        expected_substr="limit_exceeded: max_output_bytes",
    )
    require(
        decode_and_admit_xlsx_row_xml(ns_big_row, shared_table=ns_shared, max_output_bytes=20, overflow_policy="truncate_partial")
        == (None, True, 0),
        "namespaced SpreadsheetML shared-string overflow truncates pre-materialization with 0 copied bytes",
    )
    for bad_ns_xml, bad_ns_msg in (
        (f'<row xmlns="{SPREADSHEETML_NS}"><c r="XFE1"><v>1</v></c></row>', "malformed: invalid_xml"),
        (f'<s:row xmlns:s="{SPREADSHEETML_NS}"><s:c r="A1" t="s"><s:v>0</s:v></s:c></s:row>', "missing sharedStrings table"),
        ('<row xmlns="urn:example:alien"><c r="A1"><v>1</v></c></row>', "bad <row> root tag"),
    ):
        assert_semantic_failure(
            lambda x=bad_ns_xml: decode_and_admit_xlsx_row_xml(x, shared_table=None),
            f"bad namespaced XLSX row ({bad_ns_msg}) rejected",
            expected_substr=bad_ns_msg,
        )

    total_neg = SCHEMA_NEG_CONTROLS + SEMANTIC_NEG_CONTROLS
    print(
        f"docprims-extraction/v0: all schemas, {len(EXPECTED_EXAMPLE_FILES)} inventoried examples, "
        f"geometry/rotation/admission vectors, cross-artifact JCS tie-outs, and {total_neg} negative controls "
        f"({SCHEMA_NEG_CONTROLS} schema + {SEMANTIC_NEG_CONTROLS} semantic) PASSED."
    )


if __name__ == "__main__":
    main()
