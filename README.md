# PFF archive binary structure specification

This document defines the exact byte layout and field semantics for the PFF archive format. All multibyte integer fields are little-endian.

---

## Overview

The archive contains four logical sections in sequence:

- Header (fixed 20 bytes)
- Content section (variable size) — concatenated raw file data
- Metadata section (variable size) — contiguous block of fixed-size records, one for each file
- Footer (fixed 12 bytes) — a specific trailer marker

Each metadata record is self-contained and begins with a 4-byte flag indicating if it represents an active file or dead space.

---

## Header

The first 20 bytes of the file constitute the header.

| Offset (hex) | Size | Constant/field name | Description |
| --- | --- | --- | --- |
| 0x00 | 4 | PFF_HEADER | Unsigned 32-bit integer, must be 20 (0x14). |
| 0x04 | 4 | HEADER_MAGIC | ASCII characters "PFF". |
| 0x08 | 4 | num_files | Unsigned 32-bit integer: the total number of metadata records (both active and dead) in the archive. |
| 0x0C | 4 | CONTENT_MARKER | 4-byte constant value: 0x24 0x00 0x00 0x00. |
| 0x10 | 4 | offset_mapping | Unsigned 32-bit integer pointing to the byte immediately after the end of the content section. |

### Notes

- The content section begins at byte offset 0x14 (20).
- offset_mapping defines the boundary between the content and metadata sections. For an archive with no files, this value equals the header size (20).

---

## Content section

- Begins immediately after the header at offset 0x14.
- Contains raw file bytes concatenated sequentially.
- No padding or separators are inserted between the data of different files.
- The total length of this section is offset_mapping - HEADER_SIZE.

---

## Metadata section

Follows the content section immediately with no separator.

- Consists of num_files records, each with a fixed size of 36 bytes.
- The starting offset of this entire section can be calculated as:
  - MetadataStart = archive_total_size - FOOTER_SIZE - (num_files × 36)

### Metadata record layout (36 bytes)

| Offset in block | Size | Field name | Description |
| --- | --- | --- | --- |
| +0 | 4 | flag | Unsigned 32-bit integer: 0 = live file, 1 = dead space. |
| +4 | 4 | offset | Unsigned 32-bit: absolute byte offset from the start of the archive where the file's content begins. |
| +8 | 4 | size | Unsigned 32-bit: size in bytes of the file content. |
| +12 | 4 | timestamp | Unsigned 32-bit: Unix timestamp (seconds since epoch). |
| +16 | 16 | filename | UTF-8 bytes, padded with nulls to 16 bytes. Effective max length is ≤ 15 bytes. |
| +32 | 4 | padding | 4 null bytes, reserved for alignment. |

### Validation rules for a record

- **Nonnegative size:** size ≥ 0
- **Valid offset:** offset ≥ HEADER_SIZE
- **No overlap:** offset + size ≤ MetadataStart (content must not overlap with metadata or footer)

---

## Footer

The footer is the final 12 bytes of the file and must have this exact structure:

| Offset from end | Size | Constant | Description |
| --- | --- | --- | --- |
| -12 | 4 | FOOTER_EXTRA_NULLS | 4 null bytes (0x00). |
| -8 | 4 | FOOTER_PREFIX | 4 null bytes (0x00). |
| -4 | 4 | FOOTER_MARKER | ASCII characters "KING". |

The full 12-byte footer sequence is: 00 00 00 00 00 00 00 00 4B 49 4E 47.

---

## Quick reference

| Item | Value |
| --- | --- |
| HEADER_SIZE | 20 bytes |
| METADATA_BLOCK_SIZE | 36 bytes |
| FOOTER_SIZE | 12 bytes |
| CONTENT_MARKER | 24 00 00 00 (hex) |
| Footer bytes | 8 nulls followed by 4B494E47 |
