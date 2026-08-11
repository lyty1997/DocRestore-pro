# Copyright 2026 @lyty1997
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

"""输入源渲染层：把非图片输入（PDF 等）逐页渲染成 PNG，供既有图片链路消费。"""

from docrestore.pipeline.render.pdf import (
    PdfRenderResult,
    is_pdf_rendered_dir,
    render_pdf_to_dir,
    safe_pdf_stem,
)
from docrestore.pipeline.render.pptx import (
    PptxIngestResult,
    PptxIngestUnavailable,
    pptx_to_markdown,
    safe_pptx_stem,
)
from docrestore.pipeline.render.pptx_slides import (
    PptxSlideRenderUnavailable,
    render_pptx_to_dir,
    soffice_available,
)

__all__ = [
    "PdfRenderResult",
    "is_pdf_rendered_dir",
    "render_pdf_to_dir",
    "safe_pdf_stem",
    "PptxIngestResult",
    "PptxIngestUnavailable",
    "pptx_to_markdown",
    "safe_pptx_stem",
    "PptxSlideRenderUnavailable",
    "render_pptx_to_dir",
    "soffice_available",
]
