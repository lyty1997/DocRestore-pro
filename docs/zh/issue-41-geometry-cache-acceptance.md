<!--
Copyright 2026 @lyty1997

Licensed under the Apache License, Version 2.0 (the "License");
you may not use this file except in compliance with the License.
You may obtain a copy of the License at

http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
-->

# issue #41：identity 几何缓存验收报告

日期：2026-07-23

## 1. 验收设计

使用 2026-07-19、schema v5 的五页 UVDoc 离线评估基线作为优化前产物，并在相同 OCR 输入上以当前
production A6、16 CPU 线程、`use_doc_unwarping=false` 重跑 schema v6。逐页比较：

- 输入 SHA-256 与 OpenCV 解码尺寸；
- `result.mmd` SHA-256；
- 去掉坐标条目正文后，`label+bbox` 的规范 JSON SHA-256；
- bbox 数量；
- schema、坐标空间和坐标 PNG 数量；
- 优化前后物理图片数、字节数与整页 wall time。

提交到仓库的快照只包含摘要、计数和耗时，不包含相机文件名或 OCR 正文。自动化入口为
`scripts/verify_ocr_acceptance.py`，快照为
`tests/ocr/fixtures/issue_41_geometry_acceptance.json`。`create-geometry` 在生成脱敏快照前必须先重算实际
输入与 Markdown 的 SHA-256，并核对 schema v6 manifest 的 `input_sha256` / `result_sha256` 绑定；
陈旧或串页清单直接拒绝，不能把各文件独立取摘要后重新组合成表面自洽的快照。

## 2. 五页逐页结果

运行时为 PaddleOCR `3.7.0`、PaddleX `3.7.2`、PaddlePaddle `3.3.0`。

| 页 | 尺寸 | bbox | 正文 SHA | 几何 SHA | v6 空间 | 优化前 PNG | 优化后 PNG | 旧/新耗时 |
|---|---:|---:|---|---|---|---:|---:|---:|
| page-01 | 1395×2753 | 8 | 相同 | 相同 | input | 3,301,815 B | 0 B | 44.391/77.566 s |
| page-02 | 1876×2687 | 8 | 相同 | 相同 | input | 4,114,731 B | 0 B | 48.934/74.134 s |
| page-03 | 2605×4096 | 4 | 相同 | 相同 | input | 9,345,827 B | 0 B | 66.254/111.003 s |
| page-04 | 2367×4096 | 11 | 相同 | 相同 | input | 10,118,415 B | 0 B | 51.057/76.313 s |
| page-05 | 2740×4096 | 9 | 相同 | 相同 | input | 10,455,260 B | 0 B | 74.991/115.100 s |

五页 `result.mmd` 与纯几何摘要均为 `5/5` 字节级相同，bbox 总数保持 `40`。五个 v6 manifest 均为
`coordinate_space=input`，绑定当前输入 SHA-256，且不存在 `coordinate_image.png`。

整页 OCR 的旧/新合计 wall time 为 `285.627/454.116 s`。两轮相隔四天，系统负载和代码版本不同，
该数据只按验收要求留档，不能归因给几何发布优化，也不作为性能门禁；内容与几何使用摘要完成严格
非回归判断。

## 3. 存储结果

五页 OCR 输入共 `7,481,205 B`。旧 worker 坐标 PNG 共 `37,336,048 B`，Pipeline 还会复制同样一轮，
即 10 个重复物理图片、`74,672,096 B`。当前 identity 路径复用既有输入，worker 和 Pipeline 均不新增
几何图片，重复图片数和字节数均为 `0`；小型 v6 manifest 仍保留 bbox、输入/正文 hash、尺寸和配置/
运行时指纹。

UVDoc 开启的 `derived`、content crop、PPT 矫正、原图、侧栏二次裁剪、resume、旧 schema 失效以及
hash/path/symlink fail-closed 边界由聚焦测试覆盖；本报告补齐的是此前缺失的同一五页逐页正文/几何/
存储证据。
