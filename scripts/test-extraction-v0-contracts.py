#!/usr/bin/env python3
"""Validate contract: docprims-extraction/v0 schemas, positive examples, semantic invariants, and negative controls."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import tempfile

REPO = Path(__file__).resolve().parents[1]
BASE = REPO / "schemas/docprims-extraction/v0"
EXAMPLES = BASE / "examples"
GONEAT = shutil.which("goneat") or str(Path.home() / ".local/bin/goneat")
CRUCIBLE_COV_SCHEMA = (
    REPO.parent / "crucible/schemas/coverage-attestation/v0/coverage-attestation.schema.json"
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


def assert_invalid_obj(schema_path: Path, obj: object, label: str) -> None:
    with tempfile.NamedTemporaryFile("w", suffix=".json", encoding="utf-8", delete=True) as tmp:
        json.dump(obj, tmp, ensure_ascii=False)
        tmp.flush()
        res = goneat_validate_data(schema_path, Path(tmp.name))
        if res.returncode == 0:
            raise ControlFailure(f"negative control unexpectedly passed ({label})")


def jcs_digest_via_goneat(data_path: Path) -> str:
    res = subprocess.run(
        [GONEAT, "canon", "jcs", str(data_path)],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return "sha256:" + hashlib.sha256(res.stdout).hexdigest()


def check_document_invariants(doc_path: Path) -> None:
    doc = read_json(doc_path)
    text_str: str = doc["text"]  # type: ignore[assignment]
    text_bytes = text_str.encode("utf-8")

    # 1. Character hygiene: XML 1.0 Char minus CR and minus DEL/C1
    for ch in text_str:
        cp = ord(ch)
        ok = (
            cp in (0x09, 0x0A)
            or (0x20 <= cp <= 0xD7FF)
            or (0xE000 <= cp <= 0xFFFD)
            or (0x10000 <= cp <= 0x10FFFF)
        ) and not (0x7F <= cp <= 0x9F)
        require(ok, f"{doc_path.name}: forbidden scalar U+{cp:04X}")

    blocks: list[dict[str, object]] = doc["blocks"]  # type: ignore[assignment]
    seen_ids: set[str] = set()
    containers: dict[str, dict[str, object]] = {}
    leaves: list[dict[str, object]] = []
    parent_to_children: dict[str, list[str]] = {}

    for blk in blocks:
        bid = str(blk["id"])
        require(bid not in seen_ids, f"{doc_path.name}: duplicate block id {bid}")
        seen_ids.add(bid)
        if "children" in blk:
            containers[bid] = blk
            parent_to_children[bid] = []
        else:
            leaves.append(blk)
            if "parent" in blk:
                pid = str(blk["parent"])
                require(
                    pid in containers,
                    f"{doc_path.name}: leaf {bid} precedes or misses parent {pid}",
                )
                parent_to_children[pid].append(bid)

    # 2. Single-LF leaf joining & exact byte-range slicing
    joined = "\n".join(str(b["text"]) for b in leaves)
    require(joined == text_str, f"{doc_path.name}: joined leaf texts != document.text")

    leaf_by_id = {str(b["id"]): b for b in leaves}
    for idx, leaf in enumerate(leaves):
        require(str(leaf["id"]) == f"b{idx}", f"{doc_path.name}: non-monotonic leaf id {leaf['id']}")
        rng: dict[str, int] = leaf["doc_text_range"]  # type: ignore[assignment]
        s, e = rng["start_byte"], rng["end_byte"]
        require(0 <= s < e <= len(text_bytes), f"{doc_path.name}: bad leaf range {s}..{e}")
        require(
            text_bytes[s:e] == str(leaf["text"]).encode("utf-8"),
            f"{doc_path.name}: leaf slice mismatch on {leaf['id']}",
        )

    # 3. Bidirectional parent/children agreement & container byte span
    for cid, cblk in containers.items():
        declared_children: list[str] = cblk["children"]  # type: ignore[assignment]
        require(
            declared_children == parent_to_children[cid],
            f"{doc_path.name}: container {cid} children mismatch",
        )
        first_leaf = leaf_by_id[declared_children[0]]
        last_leaf = leaf_by_id[declared_children[-1]]
        crng: dict[str, int] = cblk["doc_text_range"]  # type: ignore[assignment]
        require(
            crng["start_byte"] == first_leaf["doc_text_range"]["start_byte"]  # type: ignore[index]
            and crng["end_byte"] == last_leaf["doc_text_range"]["end_byte"],  # type: ignore[index]
            f"{doc_path.name}: container {cid} span does not match first..last child",
        )

    # 4. Page summary tie-out
    if "pages" in doc:
        pages: list[dict[str, int]] = doc["pages"]  # type: ignore[assignment]
        for idx, p in enumerate(pages, start=1):
            require(p["page"] == idx, f"{doc_path.name}: non-sequential page {p['page']}")
            cid = f"p{idx}"
            if p["line_count"] == 0:
                require(cid not in containers, f"{doc_path.name}: empty container {cid} present")
                require(p["utf8_bytes"] == 0 and p["scalar_count"] == 0, f"{doc_path.name}: non-zero counts on empty page")
            else:
                require(cid in containers, f"{doc_path.name}: missing container {cid}")
                c_leaves = [leaf_by_id[ch] for ch in containers[cid]["children"]]  # type: ignore[index]
                require(p["line_count"] == len(c_leaves), f"{doc_path.name}: line_count mismatch on page {idx}")
                require(
                    p["utf8_bytes"] == sum(len(str(x["text"]).encode("utf-8")) for x in c_leaves),
                    f"{doc_path.name}: utf8_bytes mismatch on page {idx}",
                )
                require(
                    p["scalar_count"] == sum(len(str(x["text"])) for x in c_leaves),
                    f"{doc_path.name}: scalar_count mismatch on page {idx}",
                )


def main() -> None:
    manifest = read_json(BASE / "contract.json")
    require(manifest["capability"] == "contract: docprims-extraction/v0", "bad capability")
    require(manifest["status"] == "proposed", "expected proposed status")

    doc_schema = BASE / str(manifest["entry_schema"])
    obj_schemas: dict[str, str] = manifest["object_schemas"]  # type: ignore[assignment]
    limits_schema = BASE / obj_schemas["limits"]
    receipt_schema = BASE / obj_schemas["receipt"]
    refusal_schema = BASE / obj_schemas["refusal"]

    for s in (doc_schema, limits_schema, receipt_schema, refusal_schema):
        goneat_validate_schema(s)

    # Positive validation of examples
    for lim_file in sorted(EXAMPLES.glob("*.limits.json")) + [EXAMPLES / "default-limits.json"]:
        assert_valid(limits_schema, lim_file)

    for doc_file in sorted(EXAMPLES.glob("*.document.json")):
        assert_valid(doc_schema, doc_file)
        check_document_invariants(doc_file)

    for rec_file in sorted(EXAMPLES.glob("*.receipt.json")):
        assert_valid(receipt_schema, rec_file)
        rec = read_json(rec_file)
        stem = rec_file.name[: -len(".receipt.json")]
        if rec["outcome"] == "ok":
            doc_file = EXAMPLES / f"{stem}.document.json"
            require(
                rec["document_jcs_sha256"] == jcs_digest_via_goneat(doc_file),
                f"{rec_file.name}: document_jcs_sha256 mismatch against goneat canon bytes",
            )

    if CRUCIBLE_COV_SCHEMA.exists():
        for cov_file in sorted(EXAMPLES.glob("*.coverage.json")):
            assert_valid(CRUCIBLE_COV_SCHEMA, cov_file)

    # Negative controls (EPR-0002: prove schema gates reject violations)
    ex1_doc = read_json(EXAMPLES / "ex1-two-page-multibyte.document.json")
    ex1_rec = read_json(EXAMPLES / "ex1-two-page-multibyte.receipt.json")
    def_lim = read_json(EXAMPLES / "default-limits.json")

    # N1: Missing capabilities token
    bad = copy.deepcopy(ex1_doc)
    bad["capabilities"] = ["contract: wrong/v0"]
    assert_invalid_obj(doc_schema, bad, "wrong capability token")

    # N2: Optional spelling violation (complete status with non-empty reasons, or partial with empty reasons)
    bad = copy.deepcopy(ex1_doc)
    bad["quality"] = {"status": "partial", "reasons": []}
    assert_invalid_obj(doc_schema, bad, "partial status with empty reasons")

    # N3: Safe integer overflow > 2^53 - 1 in bbox_mpt
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][1]["loc"]["bbox_mpt"] = [0, 0, 9007199254740992, 1000]  # type: ignore[index]
    assert_invalid_obj(doc_schema, bad, "integer > 2^53 - 1 in bbox_mpt")

    # N4: Container block carrying duplicate text field
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][0]["text"] = "duplicate"  # type: ignore[index]
    assert_invalid_obj(doc_schema, bad, "container block carrying text")

    # N5: Empty leaf text
    bad = copy.deepcopy(ex1_doc)
    bad["blocks"][1]["text"] = ""  # type: ignore[index]
    assert_invalid_obj(doc_schema, bad, "empty leaf text")

    # N6: Receipt XOR violation (outcome == ok AND refusal present)
    bad = copy.deepcopy(ex1_rec)
    bad["refusal"] = {"kind": "malformed", "code": "invalid_pdf_xref"}
    assert_invalid_obj(receipt_schema, bad, "receipt with both document digest and refusal")

    # N7: Refusal kind/code cross-mismatch (unsupported kind with malformed code)
    assert_invalid_obj(
        refusal_schema,
        {"kind": "unsupported", "code": "invalid_pdf_xref"},
        "mismatched refusal kind/code",
    )

    # N8: limit_exceeded missing required budget integer
    assert_invalid_obj(
        refusal_schema,
        {"kind": "limit_exceeded", "code": "max_output_bytes"},
        "limit_exceeded without budget",
    )

    # N9: Unknown extra field in LimitsProfile
    bad = copy.deepcopy(def_lim)
    bad["budgets"]["unknown_budget"] = 10  # type: ignore[index]
    assert_invalid_obj(limits_schema, bad, "unknown budget field")

    print("docprims-extraction/v0: all schemas, positive examples, JCS digests, and 9 negative controls PASSED.")


if __name__ == "__main__":
    main()
