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

# issue #40：CPU structure 内容级调优实测报告

日期：2026-07-18

## 1. 结论

issue 描述只说对了一半：默认文本检测参数确实会过滤真实逐行框，随后触发 layout 大框回退；但可视化中的
多行大框主要来自 layout fallback，不是 DB detector 直接把多行 contour 黏在一起。参数修复后仍残留的
首字和页尾丢失，根因是 UVDoc 把贴边像素推出固定画布；继续降低 `box_thresh` 无法恢复已经不存在的像素。

当前最佳的可生产基线是：

- structure 文本检测固定为 `det_thresh=.4 / box_thresh=.3 / unclip_ratio=1.1 / 3072 max`；
- CPU 与 GPU structure 使用完全相同的参数，不做设备特判；
- UVDoc 默认关闭，只对明显卷曲纸页按任务显式开启；屏幕拍摄、平整纸页、扫描件和 PDF 渲染页关闭；
- 保存并发布实际处理图，让 bbox、颜色采样和前端处理图使用同一像素空间；
- 侧栏二次 OCR 使用无损 PNG，并显式关闭第二次 UVDoc；
- 缓存绑定 pipeline、模型、检测参数、UVDoc 策略、裁剪配置和真实 OCR 运行时版本的指纹，旧缓存或
  跨 profile 缓存必须失效。

这套基线在代表页上把 CPU 三字符片段 F1 从 `.7934` 提升到 `.9339`，最差页从 `.6640` 提升到
`.9034`；CPU/GPU 的最终正文相同，未发现设备跷跷板。CPU 单进程峰值约 `6.4 GiB`，低于 16 GiB
部署的 `14 GiB` OCR 拒绝线。

局部多视图重识别是效果最好的下一步：两张难页继续提升到 `.9717` 和 `.9420`，好页字节级不变。
不过当前实测仍是半人工可行性原型，风险行和部分 ROI 选择含人工信息，不能直接伪装成通用生产实现。

### 1.1 UVDoc 平面/曲面受控 A/B（2026-07-18）

使用同一 `PP-DocLayout_plus-L + PP-OCRv6_medium_det/rec`、16 CPU 线程和 A6 检测参数，仅改变
`use_doc_unwarping`，并逐段阅读输出：

| pipeline / 输入 | UVDoc 关闭 | UVDoc 开启 | 生产选择 |
|---|---|---|---|
| CPU structure / 屏幕拍摄 | 9 个 bbox；保留 `README`、完整“处理流程”和 1–5 条步骤 | `README` 与“处理流程”消失，第 5 步变成无意义文本，多框贴 `x=0` | 关闭 |
| GPU VL / 屏幕拍摄 | 19 个块；保留 `README`、完整“处理流程”和 1–5 条步骤 | `README` 消失，第 5 步变成乱码，多框贴 `x=0` | 关闭 |
| CPU structure / 明显卷曲书页 | 首段变成无意义汉字，`search_exception_table` 等代码碎裂 | 恢复连贯的 `force_sig_info`、`SIGSEGV`、`search_exception_table`、`good_area` 正文与代码 | 开启 |
| GPU VL / 明显卷曲双页照片 | 主文首行更准确，但混入右侧相邻页碎片 | 去掉相邻页碎片，但贴边 `force_sig_info` 被误成 `price_sig_info` | 先裁正文，再 A/B |

屏幕页在 CPU/GPU 上方向一致；卷曲页则存在 pipeline 跷跷板，不能把 CPU structure 的收益外推成
GPU VL 的必然收益。生产接口因此采用默认关闭的任务级布尔开关，而不是自动猜测或全局固定值；用户应先
手动裁到单页正文，再根据首尾行和相邻页污染选择。真实 PaddleOCR `3.7.0` / PaddleX `3.7.2` /
PaddlePaddle `3.3.0` 已验证 CPU structure、GPU VL 的 `false/true` 构造与推理路径；开启时才加载 UVDoc。

## 2. 验收方法

实验不再以输出字符数作为质量指标。每份 Markdown 都经过实际阅读，并联合检查：

- 顺序匹配、字符编辑距离、三字符片段 precision/recall/F1；
- 首行、末行、代码标识符和已知幻觉区域；
- raw detector 框、空识别框、layout fallback、多行 fallback、触边框；
- 图片块、阅读顺序、layout bbox 与实际处理图；
- CPU/GPU 分设备结果、耗时和进程 `VmHWM`。

GPU VL 只作为次级伪参考，不当成人工金标。调优集包含难页、好页和带流程图的边缘页；另用多页验证集检查
回归。所有 CPU 结果都用 16 线程、单 worker、逐页串行；内存拒绝线为 14 GiB，给 16 GiB 机器的系统和
主进程预留约 2 GiB。

## 3. 路线 (a)：文本检测参数

受控阶梯先逐项改变阈值和 unclip，再改变 detector 内部尺寸；下表是三张代表页的 CPU 结果：

| 配置 | `det/box/unclip/limit` | 平均 F1 | 最差 F1 | 峰值 RSS | 三页耗时 |
|---|---|---:|---:|---:|---:|
| A0 默认基线 | `.3/.6/1.5/736 min` | .7934 | .6640 | 9.30 GiB | 314 s |
| A1 | `.3/.3/1.5/736 min` | .9129 | .8496 | 9.31 GiB | 333 s |
| A2 | `.3/.3/1.1/736 min` | .9237 | .8929 | 9.37 GiB | 338 s |
| A3 | `.4/.3/1.1/736 min` | .9150 | .8779 | 9.36 GiB | 326 s |
| A4 | `.4/.3/1.1/2048 max` | .9270 | .8779 | 3.97 GiB | 167 s |
| A5 | `.4/.3/1.1/2600 max` | .9339 | .9034 | 5.23 GiB | 196 s |
| **A6** | **`.4/.3/1.1/3072 max`** | **.9339** | **.9034** | **6.38 GiB** | **239 s** |

A5 与 A6 在三页正文指标上相同；A6 保留更多 detector 分辨率，验证集略稳，因此选 A6。2048 虽更快、更省
内存，但在流程图/边缘页丢文本，不能用平均值掩盖。

`box_thresh` 在 A6 其余参数冻结后继续细扫：

| `box_thresh` | CPU/GPU 内容结果 |
|---:|---|
| .25 / .275 / .30 / .3125 | 正文与 F1 相同 |
| .325 | 开始丢真实句尾，平均/最差 F1 降为约 `.9252/.8957` |
| .35 | 继续下降到约 `.9190/.8769` |

因此 `.30` 是共同稳定区的中点：相比 `.25` 少接收低分噪声，相比 `.3125` 离 `.325` 的召回断崖更远。
旧 `.3125` 不是内容级最优点。

GPU 同阶梯的方向一致；A6 的代表页 Markdown 与 CPU 相同。额外多页验证中，CPU/GPU 平均 F1 分别约
`.9512/.9508`，差异属于设备数值噪声，没有一边提高、另一边下降的设备跷跷板。

## 4. 路线 (b)：多行框水平投影二次切分

水平投影能识别“大框可能包含多行”这一风险，但对当前 A6 的残留问题没有形成可靠增益：

- 默认 A0 中最严重的大框在整宽投影上仍是一个连续墨迹带，弯曲行在不同横向位置的 y 范围互相重叠；
- A6 已恢复大多数逐行框，剩余风险框多为单行触边或画布外续行，并不存在可供投影切开的完整像素；
- 某页页底巨框的识别分数接近 1，却仍只吐出多行中的第一行；仅按低分触发会漏报，扩大触发范围又会
  切到插图、代码和正常长行；
- 二次识别不能恢复 UVDoc 已经裁掉的像素。

纯 JSON + OpenCV 几何探针约 `0.42~0.44 s/页`、峰值约 `126~129 MiB`，但本轮没有调用第二遍
recognizer，不能把“投影出两条带”冒充文字改善，也不能把该数值当成完整后处理成本。结论：保留为诊断
信号，不落默认后处理。若后续继续，应做分列/曲线基线投影，实际运行 recognizer，并以内容锚点门禁验收。

## 5. 路线 (c)：layout 区域改走整页 DBNet 行

PP-StructureV3 当前已经先做整页 DBNet OCR，再把逐行结果映射到 layout 区域；所谓“绕过 layout 内检测”
并不是一条全新的检测路径。直接用 DBNet 行重建 layout 文本的实测结果是：

- 普通正文块能得到有序逐行文本；
- 最关键的顶部、底部和 fallback 块中，DBNet 行列表为空或只剩相邻行；在一张难页中，唯一候选来自
  上一块，强制替换会把目标正文换成无关内容；
- 删除 fallback 会直接丢掉仍然正确的长句，且图片块和跨块阅读顺序需要重新实现。

结论：相对 A6 明显回归，拒绝。可把“layout 块无对应 DBNet 行”作为局部重识别风险信号，但不能把 route C
当作正文替代路径。

## 6. 路线 (d)：更换文本检测模型

当前安装栈没有 `PP-OCRv6_server_det`；可比较的 server detector 是 `PP-OCRv5_server_det`。在相同 A6
参数下，它的内容没有稳定超过 `PP-OCRv6_medium_det`，并且 CPU 峰值为：

- detector 2600：约 24.8 GiB；
- detector 3072：约 34.0 GiB。

两者都超过 14 GiB 拒绝线；GPU 内容也略差。该路线按 16 GiB 目标直接淘汰。

## 7. 路线 (e)：输入分辨率联动

冻结 A6 的 detector ceiling 为 3072，再改变整个 pipeline 的外部输入长边：

| 整体输入长边 | CPU 平均/最差 F1 | GPU 平均/最差 F1 | 结论 |
|---:|---:|---:|---|
| 原生输入 | .9339 / .9034 | .9339 / .9034 | 最佳基线 |
| 3072 | .9246 / .8779 | .9248 / .8779 | 回归 |
| 2600 | .9183 / .8578 | .9183 / .8578 | 回归 |
| 2048 | .9162 / .8393 | .9162 / .8393 | 流程图页明显回归 |

2048 会让一部分纯文本好页略好，却让流程图/边缘页明显变差，这是页面类型跷跷板；CPU/GPU 的变化方向仍
一致。最终只对文本 detector 使用 3072/max，UVDoc 和 layout 保留原生输入。

## 8. 方案 1：UVDoc 坐标真相源

PaddleOCR 的 layout/text bbox 属于 `doc_preprocessor_res.output_img`。UVDoc 是非线性形变，不能因为输入
输出宽高相同就把 bbox 叠加到 UVDoc 前的 crop。

已落地的几何契约：

- worker 在最终 `result.mmd` 完成后保存无损 `coordinate_image.png`，最后提交 `coordinates.json`；manifest
  同时绑定正文 SHA-256 与坐标图 SHA-256，加载端重算两者；任一失败或正文/几何串代就判 cache miss
  并丢弃 layout，不能只凭 PNG 格式与相同尺寸认定是当前页；新推理还会先清掉旧正文/临时 Markdown/
  图片目录，本轮未生成新 Markdown 时 fail-loud，避免把旧正文与新几何重新签成一致缓存；
- manifest 记录实际尺寸、坐标和配置指纹；模型、参数、pipeline 或侧栏裁剪配置变化会使缓存失效；
- `PageOCR.image_size` 描述 bbox 像素空间，`geometry_image_path` 指向对应图；颜色只从该图采样；
- pipeline 原子发布 `.ocr_processed/{page_key}_ocr.png`，API 优先返回它；发布失败时清理旧图并丢弃 bbox；
- 路径、symlink、PNG 格式和实际像素尺寸全部校验；basic 不复用 structure/VL 几何缓存；
- 基于坐标图的侧栏裁剪固定保存 PNG，并以 `use_doc_unwarping=false` 二次识别，避免 JPEG 损失和重复 UVDoc。
- cropped cache 缺失或损坏时，resume 会从首遍缓存 bbox 重放侧栏决策；若仍需裁剪就补跑第二遍，不能静默
  退回含侧栏的首遍正文。

真实 CPU/GPU worker 烟测均产生有效、尺寸匹配的 PNG/manifest；同页 Markdown 字节级一致。CPU 完成正常
shutdown；GPU 结果生成后触发外层 180 秒 watchdog，进程被回收，复查无遗留 GPU 进程。
对已是 UVDoc 坐标图的输入再跑 `use_doc_unwarping=false`，输出 PNG 和 Markdown 均与输入轮次
字节级一致，并正常 shutdown，证明二次 OCR 不再改变几何。
最终事务 schema 再用真实 CPU worker 冒烟：约 66 秒完成初始化、单页 OCR 和 shutdown，manifest 的
`result_sha256` 与落盘 `result.mmd` SHA-256 完全一致，坐标图为 `3072×4096` 8-bit RGB PNG。

## 9. 方案 2：局部多视图重识别

原型只处理触边且有裁字证据的 block，保留 A6 内部正文；候选来自 UVDoc ROI 加白边，或原 crop ROI 加
安全余量后局部 UVDoc。候选只能补可靠前后缀，或在基线低分且正文锚点充分时替换整行。

| 页面类型 | A6 F1 | 局部融合 F1 | 内容阅读结果 |
|---|---:|---:|---|
| 难页 A | .9034 | .9717 | 找回首字符和页尾续文，无新增幻觉 |
| 好页 | .9766 | .9766 | 0 替换，字节级不变 |
| 难页 B | .9216 | .9420 | 找回多个被裁前缀和下一行；错误候选被拒绝 |

四个最终局部视图合计推理约 50.5 秒，局部 OCR 峰值约 2.69 GiB。即把 structure 基线、ROI 构建和局部
OCR 三个独立峰值极端相加，也约 11.8 GiB，低于 14 GiB 拒绝线。

但这仍是半人工/oracle 原型：风险行、部分 ROI 尺度、候选分组含人工选择；画布外新行也还没有可证明的
bbox 映射。当前只把它作为“方案有效”的实测证据，不默认写入生产正文。生产化前必须补齐自动风险触发、
ROI 确定性排序、单调行匹配、画布外 bbox 坐标和 fail-closed 拒绝路径。

## 10. 最佳解法与工程判断

当前生产选择是 **A6 参数 + 条件 UVDoc + 处理图坐标真相源**。它同时修复主要行召回、屏幕照片误矫正和
bbox 丢失/错位；CPU/GPU 使用同一开关契约，内存满足 16 GiB 目标，改动范围与根因相称，属于刚刚好。

以下方案不进入默认路径：

- server detector：欠缺资源约束，直接超过内存线；
- 全 pipeline 统一降采样：有页面类型跷跷板；
- 水平投影和 DBNet 直出：无法恢复画布外像素，且会丢 fallback 正文；
- 直接上线当前多视图脚本：自动门禁尚未完成，结果包含人工/oracle 信息，属于欠工程且风险不可控。

局部多视图是后续优先级最高的独立改进，但必须先完成自动化验收，不能用“输出更长”作为候选选择条件。
