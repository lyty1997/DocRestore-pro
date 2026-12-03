# DocRestore Pro open-source provenance

> Status: source-boundary record. First-party code and documentation use
> Apache-2.0 as of 2026-12-02. This is not a complete third-party notice
> or an audit of an installation package.

## Public DocRestore baseline

| Record | Value |
|---|---|
| Public repository | <https://github.com/lyty1997/DocRestore> |
| Public `main` baseline | `19ca6b1444758d076d5c3e66b78f68d0066a4694` |
| Public `dev` baseline | `a9fd935e463fc37ce98f0884f73327c2e8bf7955` |
| Public release | `v1.0.0` / `477e13e4f59e652d20d6741bea37f83455592905` |
| First private-successor commit | `fffb3d545436a848c3fcb33424f3743902a78ee7` |
| Original license | Apache License 2.0 |
| Preserved license text | [`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt) |
| Repository license migration commit | `LICENSE_MIGRATION_SHA = 20edfc7af9e205a06fa5c2db92f831aa0562fec1` |
| Historical commercial release approval | `C0_SHA = pending` |

The public `main` and `dev` references above have the same file tree. The
public baseline contained no `NOTICE` file. Rights previously granted for
public material under Apache-2.0 are perpetual and remain unaffected by
this private successor or by later repository-level license changes.

The preserved Apache license file is byte-for-byte identical to the root
`LICENSE` in the audited public-derived snapshot before this migration,
including its applied `Copyright 2026 @lyty1997` notice.

## File-level license rules

The pre-migration audit snapshot was private commit
`9f2601c01270ad2254066a33b8ffed68065f9e16`. Compared with the public
`main` baseline, it contained 101 added paths, 146 modified paths, and 11
100%-similarity path renames; 316 public-baseline paths were otherwise
unchanged.

The holder chose Apache-2.0 for first-party code and documentation on
2026-12-02. Public-baseline files retain their original copyright and
license notices, and modified files retain a prominent modification notice.
The exact original content is reproducible from the public baseline commit.
Third-party files and materials with unresolved rights retain their own
terms and records. JSON, images, and other formats that cannot safely carry
comments are recorded below or in an artifact-specific notice.

## Explicit data and asset records

### Public image path moves

The following current paths are byte-identical path moves from the public
baseline and remain public-baseline material:

```text
test_images/screen_photos/1.jpg
test_images/screen_photos/2.jpg
test_images/screen_photos/3.jpg
test_images/screen_photos/4.jpg
test_images/screen_photos/5.jpg
test_images/screen_photos/6.jpg
test_images/screen_photos/7.jpg
test_images/screen_photos/8.jpg
test_images/screen_photos/9.jpg
test_images/screen_photos/10.jpg
test_images/screen_photos/11.jpg
```

### Material with unresolved distribution rights

The following files have not been confirmed as redistributable:

```text
test_images/book_photos/IMG_20260713_173237.jpg
test_images/book_photos/IMG_20260713_173240.jpg
test_images/book_photos/IMG_20260713_173247.jpg
test_images/book_photos/IMG_20260713_173250.jpg
test_images/book_photos/IMG_20260713_173258.jpg
test_images/book_photos/IMG_20260713_173303.jpg
test_images/book_photos/IMG_20260713_173312.jpg
test_images/book_photos/IMG_20260713_173315.jpg
test_images/book_photos/IMG_20260713_173323.jpg
test_images/book_photos/IMG_20260713_173327.jpg
tests/ocr/fixtures/issue_40_content_acceptance.json
tests/ocr/fixtures/issue_41_geometry_acceptance.json
```

The photographs may contain copyrighted pages, metadata, or private
information. The JSON files are derived test evidence. Their presence in
the source tree does not establish redistribution rights.

`backend/docrestore/resources/ppocr_vl_backend_lowmem.yaml` is
conservatively treated as a mixed file derived from a public OCR
configuration derived from the public baseline.

### Brand assets with recorded provenance

On 2026-07-31, the holder replaced both product Logo payloads and designated
them as commercial assets under the then-current policy. PNG files cannot
safely carry an SPDX comment, so the repository gate binds the exact paths
to their raw SHA-256 values:

| Path | Raw SHA-256 |
|---|---|
| `frontend/public/logo_dark.png` | `763dc8586d50ba294a4a5c3bdf74b28e2522d5b4e473b71916ceb4f0c8e4eee9` |
| `frontend/public/logo_light.png` | `78515eb493f2884e0ef5b5d4eb51510083fa3313848455b6b6d136b4ba8d35c7` |

The current replacement files do not carry the Google C2PA/SynthID
metadata found in the former public-baseline light Logo. That historical
payload and the Apache-2.0 rights already granted for it remain
reproducible from the public baseline; replacing the private-tree bytes
does not withdraw those rights.

This record is not independent proof of authorship or exclusive trademark
rights. Before external branding, retain the editable design source, creation or
commission record, tool/service terms, third-party material inventory, and
any required assignment. A path or hash change requires an explicit review
and manifest update; no extension-wide binary exception is allowed.

## Repository history

The holder confirmed that the private successor had not been provided to a
third party before the 2026-07-30 migration. Its history contains earlier
license notices and private-period material. Review history as well as the
current tree before publishing a full-history clone. The historical notices
document the terms used at the time.

## Release requirement

Every external artifact needs its own allowlisted file manifest, locked
component versions, third-party notices, and SBOM. The source-tree record
here is not a substitute for inspecting the actual Windows installer,
WSL root filesystem, wheel, frontend bundle, or OCI layers.
