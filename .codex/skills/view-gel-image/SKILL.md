---
name: view-gel-image
description: 查看 TIFF、高位深、超大或解码失败的科学图像时生成预览；可直接查看的普通 PNG/JPEG 不触发。
---

<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial

This file contains material from the public DocRestore baseline at
19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
DocRestore Pro modifications made after 2026-07-03 are proprietary.
-->

# 科学图像预览

先查真实格式、尺寸、mode 与页数；`.jpg` 也可能是 TIFF，文件字节数不能决定位深或是否需要转换。
只处理任务相关图像；普通可解码图像直接查看，其余先生成预览。

从仓库根目录执行，显式给出单图或已筛选目录：

```bash
python3 .codex/skills/view-gel-image/scripts/compress_for_preview.py path/to/image.tiff
```

- 依赖 NumPy、Pillow、scikit-image；输出在仓库 `outputs/preview/<stem>.png`，默认长边 1280，
  用 `LONG_EDGE` 调整。目录仅处理直接子文件；同 stem 会覆盖，来源不同须隔离输出，不能覆盖旧图。
- 脚本取首帧、RGB 均值灰度（丢弃 alpha）、min-max 归一化为 uint8 并下采样。多页、颜色 / 透明度
  重要时须另查对应页或原图局部；离群高亮压暗时可另做分位数拉伸并说明变换。
- 用图片查看工具打开实际产物后再回答；旧预览仅在来源、页码和参数一致且比原图新时复用。
- 保留原图；预览不能用于定量比较、ROI 检测或正式算法输入。不自动上传私有图像，说明所看页 / 区域、
  关键变换和无法判断之处。
