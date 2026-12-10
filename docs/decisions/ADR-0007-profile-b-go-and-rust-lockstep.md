# ADR-0007: Profile B Go and Rust Lockstep Core, Single Rust Crate, and Public Cutover

> **Status**: Proposed
> **Date**: 2026-12-10
> **Supersedes**: [ADR-0002](ADR-0002-crate-structure.md)

## Context

`docprims` `v0.1.0` through `v0.1.4` followed a Profile A architecture:
- Four unpublished Rust library/CLI crates (`docprims-core`, `docprims-text`, `docprims-ooxml`, `docprims-cli`),
- A C-ABI crate (`ffi/docprims-ffi`) and nested `cgo` Go module (`bindings/go/docprims`) carrying ~163 MB of prebuilt static and shared archives in git history, and
- A `napi-rs` native addon published to npm as `@3leaps/docprims` (`0.1.0`..`0.1.4`).

That layout exhibits three structural problems:
1. Go callers must enable `cgo`, carry platform-specific native archives, and risk duplicate Rust runtime symbol collisions when linking alongside another Rust `staticlib`.
2. Committed prebuilt native libraries break tag-to-artifact provenance (`PDR-0008`, `PDR-0010`).
3. Permissive (`MIT OR Apache-2.0`), pure-Go (`CGO_ENABLED=0`) document and PDF text extraction is scarce in open source; Go consumers need a native pure-Go library, while Rust consumers want one clean crate rather than four unpublished workspace subcrates.

Crucible `ADR-0018` defines **Profile B** (parallel pure-Go and Rust implementations locked under one contract, one `VERSION`, one `vX.Y.Z` release tag, and one independently authored conformance suite).

## Decision

1. **Profile B Architecture (`Go` + `Rust` Core First)**:
   `docprims` transitions in `v0.2.0` to a **Profile B** primitive implementing `contract: docprims-extraction/v0` ([DDR-0002](DDR-0002-extraction-v0-contracts-and-profiles.md)) and `docprims-text-assembly/v0` ([`docs/spec/text-assembly-v0.md`](../spec/text-assembly-v0.md)).
2. **Pure-Go Implementation (`extract/` in root `go.mod`)**:
   - Module `github.com/3leaps/docprims` at repository root (`CGO_ENABLED=0`), depending only on the Go standard library and `github.com/3leaps/canonprims` for RFC 8785 JCS canonicalization.
   - Format families live in subpackages (`extract/pdf`, `extract/ooxml`, `extract/xml`) under the `extract` dispatcher.
   - `v0.2.0` Go format capabilities: `pdf`, `docx`, `xlsx`, `pptx`, `xml`. Unimplemented formats (`markdown`, `html` in `v0.2.0`) return deterministic `unsupported: format_not_implemented_in_tree` refusals verified by conformance vectors.
3. **Single Rust Library Crate + Thin CLI Crate**:
   - Merge `docprims-core`, `docprims-text`, and `docprims-ooxml` (plus new `pdf` module) into one library crate `crates/docprims` (`#![forbid(unsafe_code)]`, MSRV `1.88`), paired with `crates/docprims-cli` (`#![forbid(unsafe_code)]`).
   - Format families are Cargo features (`pdf`, `ooxml`, `text`, all enabled by default); disabling a feature drops its dependency closure and returns `unsupported: format_disabled`.
4. **Pure Byte-Slice Library Boundary**:
   - Both library trees accept raw document bytes (`[]byte` / `&[u8]`), explicit `Format`, and explicit `LimitsProfile`, and perform **zero** filesystem, network, environment, clock, or random-number access. File I/O and `coverage-attestation/v0` timestamp/UUID stamping belong exclusively to CLI or outer caller wrappers.
5. **Retire C-ABI, `cgo`, and `napi-rs` Prebuilds; Defer Bindings**:
   - Remove `ffi/docprims-ffi`, `cbindgen.toml`, `bindings/go/docprims` (and vendored static/shared archives), and `bindings/typescript` `napi-rs` prebuild workflows.
   - TypeScript (`@3leaps/docprims`) and Python (`docprims` on PyPI) remain declared `planned` in `.fulmen/repo.yaml` during `v0.2.0` while the locked pure-Go and Rust core implementations and PDF engine harden.
6. **Truthful `.fulmen/repo.yaml` Lifecycle & Independent Conformance**:
   - `.fulmen/repo.yaml` declares `profile_status: bootstrapping` with the active `operating_trees` list during bring-up, and transitions to `profile_status: locked` only when both Go and Rust pass independently authored `3leaps/doccorpus` expectations and `make crosscheck` JCS byte-identity checks.
7. **Public Cutover Note (`0.1.x` -> `0.2.0`)**:
   - **crates.io & PyPI**: No `0.1.x` packages were ever published; `v0.2.0` is the initial crates.io publication for `docprims`.
   - **Go Module Cutover**: Historical nested `cgo` tags `bindings/go/docprims/v0.1.0..v0.1.4` remain immutable historical tags; `v0.2.0+` resolves at root module `github.com/3leaps/docprims` via the single signed `v0.2.0` tag (`ADR-0018` §4.3).
   - **npm Cutover**: `@3leaps/docprims` `0.1.0..0.1.4` (`napi-rs`) is superseded by the `0.2.x` Profile B line; any npm deprecation notice or registry action is executed exclusively by the human maintainer.

## Consequences

### Positive
- Go consumers import `github.com/3leaps/docprims/extract` with `CGO_ENABLED=0`, zero C toolchains, and zero staticlib symbol collisions.
- Zero binary archives remain in the working tree; every release asset traces to a verified signed tag (`PDR-0008`, `PDR-0010`).
- Rust consumers get a single `docprims` crate with feature-gated format closures and `#![forbid(unsafe_code)]`.

### Negative
- Both Go and Rust implementations of PDF, OOXML, and XML must be maintained in byte-for-byte behavioral lockstep.
- TypeScript and Python bindings are deferred until after the Rust + Go `v0.2.0` core lands.
