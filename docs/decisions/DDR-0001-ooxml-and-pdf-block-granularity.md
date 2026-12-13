# DDR-0001: Paginated Container and Coarse Block Granularity Across PDF and OOXML

> **Status**: Proposed
> **Date**: 2026-12-10
> **Supersedes**: [SDR-0002](SDR-0002-ooxml-v0-block-granularity.md)

## Context

[SDR-0002](SDR-0002-ooxml-v0-block-granularity.md) established coarse-grained leaf blocks for OOXML (`docx:paragraph`, `xlsx:row`, `pptx:paragraph`) to keep `max_blocks` bounded and ordering deterministic, and was originally filed under the legacy `SDR` prefix. Under the Crucible `ADR-0003` `*DR` taxonomy, output structure and block granularity belong in a **Design Decision Record (`DDR`)**, while `v0.2` adds PDF extraction where downstream verification, citation (`sourcerender/v0`), and layout workflows require both page-level and line-level addressing without doubling JSON payload sizes.

## Decision

1. **Two-Level Container-to-Leaf Hierarchy for Paginated Formats (`PDF`, `PPTX`)**:
   - **PDF** emits `pdf:page` container blocks (`id: "p<1-based-page>"`) referencing ordered `pdf:line` leaf blocks (`id: "b<0-based-seq>"`, `parent: "p<page>"`).
   - **PPTX** emits `pptx:slide` container blocks (`id: "p<1-based-slide>"`) referencing ordered `pptx:paragraph` leaf blocks (`parent: "p<slide>"`).
   - Every walked page or slide (`1..K`) is recorded in `document.pages[]` with explicit `utf8_bytes`, `scalar_count`, `line_count`, `image_count`, `unmapped_glyph_count`, and millipoint dimensions (`width_mpt`, `height_mpt`, `rotation_deg`). Pages or slides with zero emitted leaf blocks remain in `pages[]` and omit their empty container block from `blocks[]`.
2. **Flat Coarse Leaf Blocks for Non-Paginated Formats (`DOCX`, `XLSX`, `Markdown`, `HTML`, `XML`)**:
   - Retains `docx:paragraph`, `xlsx:row` (carrying structured `cells: string[]` alongside tab-joined `text`), `markdown:{heading,paragraph,list_item,code}`, `html:{heading,paragraph,list_item,code,blockquote}`, and `xml:text`, omitting `pages` and `parent`.
3. **Zero Text Duplication & Single-LF Span Invariant**:
   - `document.text` joins all emitted leaf blocks in pre-order document traversal with a single LF (`"\n"`), across page boundaries as well as within pages.
   - Leaf blocks carry non-empty `text` and half-open UTF-8 `doc_text_range: {start_byte, end_byte}` slicing `document.text`.
   - Container blocks (`pdf:page`, `pptx:slide`) **omit `text`**, list `children: ["b...", ...]`, and carry `doc_text_range` spanning `[first_child.start_byte, last_child.end_byte)`.
4. **Deferred Layout Role Classification**:
   - Semantic layout `role` labels (such as running headers, running footers, watermarks, captions, and tables) are omitted completely in `v0.2.0` so canonical JSON has zero optional or partially populated spellings; future role and table extensions enter via a bumped text-assembly profile revision.

## Consequences

- Downstream consumers get O(1) UTF-8 byte slicing at both page and line granularity without 2x string duplication in canonical JSON.
- Image-only or blank pages are explicitly visible in `pages[]` without polluting `blocks[]` with empty containers or empty text ranges.
