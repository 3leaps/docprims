# Decision Records

This directory contains decision and governance records for `docprims`, following the Crucible `ADR-0003` `*DR` taxonomy (`ADR`, `DDR`, `SecDR`, `PDR`, `EPR`).

## Record Types

| Prefix | Type | Purpose |
| ------ | ---- | ------- |
| `ADR` | Architecture Decision Record | Structural boundaries, polyglot profile, crate/module layout |
| `DDR` | Design Decision Record | Data contracts, schemas, block granularity, wire semantics |
| `SecDR` | Security Decision Record | Threat models, resource limits, encryption posture, refusal controls (`SDR` is legacy/superseded) |
| `PDR` | Process Decision Record | Release ceremonies, dependency policies, qualification workflows |
| `EPR` | Engineering Principle Record | Standing engineering trade-offs (canonical upstream in `3leaps/crucible`) |

## Index

### Architecture Decision Records (`ADR`)

| ID | Title | Status | Date |
| -- | ----- | ------ | ---- |
| [ADR-0001](ADR-0001-license-policy.md) | License Policy | Accepted | 2025-01-25 |
| [ADR-0002](ADR-0002-crate-structure.md) | Crate Structure | Superseded by [ADR-0007](ADR-0007-profile-b-go-and-rust-lockstep.md) | 2025-01-25 |
| [ADR-0003](ADR-0003-input-validation-policy.md) | Input Validation Policy | Accepted | 2025-01-25 |
| [ADR-0004](ADR-0004-stdout-purity.md) | Stdout Purity for CLI Composability | Accepted | 2025-01-25 |
| [ADR-0006](ADR-0006-typescript-npm-publishing.md) | TypeScript npm Publishing Standard | Accepted (0.1.x `napi-rs`; bindings deferred in v0.2 per ADR-0007) | 2026-01-31 |
| [ADR-0007](ADR-0007-profile-b-go-and-rust-lockstep.md) | Profile B Go and Rust Lockstep Core, Single Rust Crate, and Public Cutover | Proposed | 2026-12-10 |

### Design Decision Records (`DDR`)

| ID | Title | Status | Date |
| -- | ----- | ------ | ---- |
| [DDR-0001](DDR-0001-ooxml-and-pdf-block-granularity.md) | Paginated Container and Coarse Block Granularity Across PDF and OOXML | Proposed (supersedes [SDR-0002](SDR-0002-ooxml-v0-block-granularity.md)) | 2026-12-10 |
| [DDR-0002](DDR-0002-extraction-v0-contracts-and-profiles.md) | Extraction v0 Contract Family, Canonical Receipts, and Coverage Composition | Proposed | 2026-12-10 |

### Security Decision Records (`SecDR` / historical `SDR`)

| ID | Title | Status | Date |
| -- | ----- | ------ | ---- |
| [SecDR-0001](SecDR-0001-container-and-pdf-resource-bounds.md) | Container and PDF Resource Bounds, Encryption Posture, and Refusal Precedence | Proposed | 2026-12-10 |
| [SDR-0002](SDR-0002-ooxml-v0-block-granularity.md) | OOXML v0 Block Granularity | Superseded by [DDR-0001](DDR-0001-ooxml-and-pdf-block-granularity.md) | 2026-01-27 |

## Naming & Lifecycle

1. Name files `<TYPE>-<NNNN>-<kebab-slug>.md` (4-digit zero-padded, monotonic per type, never reused).
2. Lifecycle: `Proposed -> Accepted -> (Superseded | Rejected | Withdrawn)`.
