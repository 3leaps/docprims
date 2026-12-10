# docprims v0.2 Build Specification (Profile B Relaunch)

- **Status:** Proposed WP0 Foundation (`2026-12-10`)
- **Decision Records:**
  - [ADR-0007](decisions/ADR-0007-profile-b-go-and-rust-lockstep.md) — Profile B architecture, pure-Go + single-crate Rust core, C-ABI/`cgo`/`napi-rs` retirement, public cutover
  - [DDR-0001](decisions/DDR-0001-ooxml-and-pdf-block-granularity.md) — `pdf:page` -> `pdf:line` hierarchy and OOXML coarse block granularity (supersedes `SDR-0002`)
  - [DDR-0002](decisions/DDR-0002-extraction-v0-contracts-and-profiles.md) — `contract: docprims-extraction/v0` family, canonical JCS `document`, `receipt`, `limits`, and `coverage-attestation/v0` composition
  - [SecDR-0001](decisions/SecDR-0001-container-and-pdf-resource-bounds.md) — 14-budget `LimitsProfile`, empty-user-password `/Standard` R2–R6 encryption posture, skipped image codecs, and 5-phase refusal precedence
- **Normative Profile & Schemas:**
  - [`docs/spec/text-assembly-v0.md`](spec/text-assembly-v0.md) (`docprims-text-assembly/v0`)
  - [`schemas/docprims-extraction/v0/`](../schemas/docprims-extraction/v0/README.md) (`contract: docprims-extraction/v0`)

---

## 1. Deliverables & Surface Map (`v0.2.0`)

| Surface | Path | Package / Module | `v0.2.0` Status & Capabilities |
| :--- | :--- | :--- | :--- |
| **Pure-Go Core** | `extract/` (root `go.mod`) | `github.com/3leaps/docprims/extract` | **Shipped (`CGO_ENABLED=0`)**: `pdf`, `docx`, `xlsx`, `pptx`, `xml` (`markdown`, `html` refuse with `unsupported: format_not_implemented_in_tree`) |
| **Rust Core** | `crates/docprims` | `docprims` (crates.io) | **Shipped (`#![forbid(unsafe_code)]`)**: `pdf`, `docx`, `xlsx`, `pptx`, `xml`, `markdown`, `html` (Cargo features `pdf`, `ooxml`, `text`, all default) |
| **CLI** | `crates/docprims-cli` | `docprims-cli` | **Shipped (`#![forbid(unsafe_code)]`)**: CLI file I/O, stdout purity (`ADR-0004`), `version --extended`, optional receipt & `coverage-attestation/v0` sidecars |
| **TypeScript** | `bindings/typescript` | `@3leaps/docprims` (npm) | **Planned / Deferred** (after Go + Rust core & PDF engine stabilize; `0.1.4` `napi-rs` superseded) |
| **Python** | `bindings/python` | `docprims` (PyPI) | **Planned / Deferred** (after Go + Rust core & PDF engine stabilize) |

### Hard Rules
1. **Pure Byte-Slice Library Boundary**: Both `extract` (Go) and `docprims` (Rust) accept `bytes + Format + LimitsProfile` and perform zero filesystem, network, environment, clock, or RNG operations.
2. **Dependency Hygiene**:
   - Go: Standard library + `github.com/3leaps/canonprims` (`CGO_ENABLED=0`).
   - Rust: Permissive (`MIT OR Apache-2.0`) crates.io dependencies passing `cargo deny check`, `#![forbid(unsafe_code)]`, plus `canonprims` for RFC 8785 JCS canonicalization.
3. **Independent Evidence (`EPR-0005`)**:
   - Conformance and hostile expectations live in **`3leaps/doccorpus`**, authored independently from `docs/spec/text-assembly-v0.md` and format specifications (never snapshotted from either implementation).
   - Comparative baseline benchmarking and out-of-process containment verification run through **`3leaps/docpresser`** (Wave 2 XML/OOXML and Wave 3 PDF/OOXML containers) and **`fulmenhq/fuzzmuster`** (`mode: replay` in public CI).
4. **Release Provenance (`PDR-0008`, `PDR-0010`)**:
   - Single OpenPGP-signed tag `vX.Y.Z` releasing Rust and root Go module together; committed in-tree public signing keys and `decernor`-verified fingerprint anchors; read-only CI; verified draft staging before immutable GitHub Release promotion.

---

## 2. Work Packages & Qualification Gates

| WP | Scope | Exit Gate |
| :--- | :--- | :--- |
| **WP0** | `schemas/docprims-extraction/v0/`, `docs/spec/text-assembly-v0.md`, `ADR-0007`, `DDR-0001`, `DDR-0002`, `SecDR-0001`, `.fulmen/repo.yaml`, reference schema examples | Schema validation and contract review sign-off |
| **WP1** | Independent `3leaps/doccorpus` synthetic conformance, hostile bomb, and small stress specimens + expected `document` JCS digests, `refusal` codes, and `coverage-attestation/v0` claims/gaps | Independent corpus pin published and reviewed (`EPR-0005`) |
| **WP2** | Pure-Go engine (`extract/`, `extract/pdf`, `extract/ooxml`, `extract/xml`): XRef tables/streams, `ObjStm`, `/Prev` + bounded recovery, `Flate`/`LZW`/`ASCII85`/`ASCIIHex`/`RunLength`, `/Standard` R2–R6 empty-user-password decryption, `Type0`/CID + `/ToUnicode` + standard encodings/AGL, zero-float fixed-point geometry, OOXML actual-byte limits, `fuzzmuster` `go-native` targets | Passes pinned `doccorpus` conformance + hostile tiers; `.fulmen/repo.yaml` `operating_trees: [go]` |
| **WP3** | Merge Rust workspace into `crates/docprims` + `crates/docprims-cli` (`#![forbid(unsafe_code)]`), implement Rust PDF + `docprims-extraction/v0` + `canonprims` JCS, character-hygiene and non-empty-block invariants, retire `ffi/` + `cgo` + `napi-rs` | `make crosscheck` byte-identical JCS parity across Go & Rust on all shared `doccorpus` vectors; `.fulmen/repo.yaml` `profile_status: locked` |
| **WP4** | `docpresser` driver integration & baseline comparison (`pdftotext`, `mutool`, `pypdf`), `PDR-0008` + `PDR-0010` release pipeline & public-surface checks | Release verification and maintainer sign-off for `v0.2.0` |
