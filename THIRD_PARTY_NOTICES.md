# Third-party notices

> **INCOMPLETE — NOT APPROVED FOR EXTERNAL DISTRIBUTION**
>
> This source-tree inventory is a release gate, not a complete notice file
> for a commercial artifact. Do not distribute an installer, container,
> wheel, frontend bundle, model package, or offline archive using this file
> as-is.

## Historical DocRestore baseline

This repository contains material from the historical public DocRestore
project under Apache License 2.0. The exact baseline, modification rules,
and preserved license text are recorded in
[`OPEN_SOURCE_PROVENANCE.md`](OPEN_SOURCE_PROVENANCE.md) and
[`LICENSES/Apache-2.0.txt`](LICENSES/Apache-2.0.txt).

## Inventory sources that still require resolution

The final notice for each release must be generated from the exact artifact,
not only from development manifests. At minimum, audit:

- Python packages and transitive dependencies declared through
  `pyproject.toml` and installed by setup scripts;
- frontend packages incorporated into the production bundle, using both
  `frontend/package.json` and the exact lock file;
- Android JavaScript and Gradle dependencies incorporated into the development
  build or APK, using `mobile/package-lock.json`, the generated Gradle graph,
  and the exact native artifact inventory;
- Conda, CUDA, OCR runtimes, system libraries, document converters, fonts,
  and other native components;
- model code, remote code, tokenizer/config files, and model weights;
- container base images, WSL root filesystems, Windows runtimes, and
  installer tooling;
- copied source, icons, logos, screenshots, test data, and generated
  assets.

Each released component record must include:

| Field | Required value |
|---|---|
| Component | Package, model, font, image, runtime, or image name |
| Fixed identity | Exact version, revision, commit, or image digest |
| Source | Authoritative upstream URL |
| Integrity | SHA256 or image digest |
| Copyright | Upstream copyright notice |
| License | SPDX identifier or exact custom-license name |
| License text | Path included in the release |
| Packaged form | Source, wheel, DLL, bundle, weights, and so on |
| Modification | Whether modified and where its notice appears |
| Commercial redistribution | Reviewed yes/no decision |
| Upstream NOTICE | Required location in the release |

The first source-tree review and its evidence are recorded in
[`docs/zh/third-party-license-audit.md`](docs/zh/third-party-license-audit.md).
It is an engineering audit, not a substitute for the final artifact notice
or legal advice.

## Current source-tree findings

- The lightweight Python runtime is predominantly under permissive
  licenses. NumPy, OpenCV, PDFium, and other binary wheels still require
  preservation of their complete bundled third-party license sets.
- The locked frontend runtime graph contains MIT, BSD-2-Clause, and ISC
  packages and no identified strong or weak copyleft package. KaTeX fonts
  and glyph data require SIL OFL-1.1 notices, Marked has an additional
  upstream notice, and `@arnog/colors@0.5.0` lacks a recoverable copyright
  notice in its tarball.
- PaddlePaddle, PaddleOCR, PaddleX, Paddle model cards reviewed in this
  pass, and DeepSeek-OCR-2 are principally Apache-2.0. Exact code commits,
  model revisions, files, and hashes remain unlocked.
- spaCy and the reviewed `en_core_web_md`/`zh_core_web_md` 3.8.0 model
  packages are marked MIT, with additional source attributions that must
  be preserved from the official model packages.
- `easydict` is LGPL-3.0. OpenCV/Paddle/vLLM resolution samples contain
  additional LGPL components. Proprietary distribution is not
  automatically prohibited, but the final packaging and EULA must satisfy
  the applicable replacement, notice, source-availability, and
  reverse-engineering carve-out requirements.
- NVIDIA CUDA/cuDNN and similar runtime components are proprietary and may
  be redistributed only within the vendor's expressly permitted runtime
  scope.

## Known exclusions and unresolved blockers

The following are excluded from every commercial artifact until the stated
issue is resolved:

- `aistudio-sdk`: no clear redistribution license was found in the
  reviewed package;
- PyMuPDF: not currently installed by the project setup, and not approved
  under its AGPL-3.0/commercial dual-license model;
- `easydict`: until it is replaced or an LGPL-compliant packaging design
  is approved;
- `@arnog/colors@0.5.0`: until an authoritative copyright and MIT notice is
  obtained, or the dependency is upgraded/replaced;
- repository test images, book photographs, OCR fixtures derived from
  them, unused third-party social icons, and model/cache directories;
- the current replacement product logos for external branding, until
  editable design sources, creation/commission records, applicable tool
  terms, third-party material inventory, and any required assignment are
  retained and approved;
- an existing Conda environment, CUDA toolkit, `node_modules`, or any
  developer cache copied wholesale.

Development dependencies are not automatically release dependencies, and
their presence in this source tree does not mean they are approved for
redistribution.
