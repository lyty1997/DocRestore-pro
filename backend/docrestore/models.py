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
# SPDX-License-Identifier: Apache-2.0
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modified this file after 2026-07-03.

"""跨模块数据对象定义

按数据流顺序：OCR 产物 → 合并中间产物 → 合并结果 → LLM 分段/精修 → 最终输出 → 进度
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from docrestore.privacy.patterns import RedactionSpan


@dataclass
class Region:
    """图片中检测到的区域（插图/截图）"""

    bbox: tuple[int, int, int, int]  # 像素坐标 (x1, y1, x2, y2)
    label: str  # 区域描述
    cropped_path: Path | None = None  # 裁剪后保存路径（OCR 阶段填充）


@dataclass
class TextLine:
    """单行文字识别结果（OCR 引擎提供的行级 bbox + text）

    用于 AGE-8 IDE 代码场景：从 PageOCR 的行级输出做布局聚类。代码模式
    只依赖这个抽象产物，不依赖具体 OCR provider；任意引擎只要填充
    ``PageOCR.text_lines`` 即可接入。
    """

    bbox: tuple[int, int, int, int]  # (x1, y1, x2, y2) 像素坐标
    text: str
    score: float


@dataclass
class LayoutRegion:
    """OCR 版面块，含所在像素空间的 bbox、类型、内容和裁图引用。

    文档模式用原生块核实侧栏和定位来源，PPT 模式用它按版面摆放图文。
    """

    bbox: tuple[int, int, int, int]  # (x1, y1, x2, y2) 像素坐标（落在 image_size 内）
    label: str  # paragraph_title/text/figure_title/table/image/chart
    content: str  # 文字类=文字/HTML 表；image/chart=空串（见 image_ref）
    image_ref: str = ""  # image/chart 专用：认领到的 images/N.jpg（相对引用）
    #: 前景(文字)色 / 背景色（捕获期采样，§11）；弃权=None→渲染退默认黑字无填充。
    fg_color: tuple[int, int, int] | None = None
    bg_color: tuple[int, int, int] | None = None


@dataclass
class PageOCR:
    """单张照片的 OCR 结果"""

    image_path: Path  # 原始照片路径
    #: bbox 所属像素空间的尺寸 (width, height)；启用 UVDoc 时不是原图尺寸。
    image_size: tuple[int, int]
    raw_text: str  # OCR 原始输出（含 grounding 标签）
    #: 本页实际喂给 OCR 的输入图。任务级手动裁剪后 ``image_path`` 会恢复为
    #: 原图以保留来源标识，而 bbox / ``image_size`` 仍属于此输入图坐标空间。
    ocr_input_path: Path | None = None
    cleaned_text: str | None = None  # None 表示尚未清洗，空串是有效的处理结果。
    regions: list[Region] = field(default_factory=list)
    output_dir: Path | None = None  # {output_dir}/{image_stem}_OCR/
    has_eos: bool = True  # 是否正常结束
    #: 行级 bbox + text + score。代码模式必填，用于行号列锚点布局识别。
    #: 不支持行级输出的 OCR 引擎可留空，代码模式会给出能力错误。
    text_lines: list[TextLine] = field(default_factory=list)
    #: 文档清洗/定位和 PPT 版面导出共用原生区域。无版面能力的引擎留空。
    layout_regions: list[LayoutRegion] = field(default_factory=list)
    #: bbox 所属像素空间相对该次 worker 输入的来源。``input`` 表示与该次
    #: OCR 输入逐像素一致；``derived`` 表示 UVDoc 等预处理后的独立像素平面。
    #: 无可信几何输出时留空；侧栏二次裁图本身是第二次 OCR 的 input。
    coordinate_space: Literal["input", "derived"] | None = None
    #: layout/text bbox 所属的实际像素图。UVDoc 为非线性形变，不能把其 bbox
    #: 直接叠加到 ``image_path``；无几何输出的引擎留空。
    geometry_image_path: Path | None = None
    #: ``geometry_image_path`` 文件字节的 SHA-256；与 path/space 同生同灭。
    geometry_sha256: str | None = None
    #: 生产者已按相邻原页归并时，记录本页之前的实际分隔。
    source_join: str | None = None
    #: 来源范围的实体检查失败时，消费者须按请求策略阻断并报告。
    pii_check_incomplete: bool = False
    #: 已检查文本的摘要；任何后续修改均须重新检查。
    pii_checked_sha256: str | None = None
    #: 文字区域已按来源上下文检查并投影。
    pii_layout_checked: bool = False
    #: 版面文字无法完整映射到已检查来源时，该页导出退回正文流。
    pii_layout_unavailable: bool = False
    #: 已发现敏感版面证据但无法映射；不同于用户显式允许的模型缺失。
    pii_layout_mapping_incomplete: bool = False
    #: 原页或版面确认、正文尚未应用的编辑；坐标只对清洗原页有效。
    pii_source_edits: tuple[RedactionSpan, ...] = ()
    #: 本地成稿前尚不能唯一映射的版面候选，逐一核对整篇实际脱敏结果。
    pii_layout_ambiguous_edits: tuple[RedactionSpan, ...] = ()
    #: 显式本机复核使用的原始照片快照摘要，不包含路径或正文。
    pii_review_input_sha256: str | None = None
    #: 本次复核预期页数，防止 OCR 中途中断时发布不完整的复核清单。
    pii_review_input_count: int | None = None
    #: 版面首次检查前的区域和随后跨页继承的编辑，仅供生产者完成定位投影。
    pii_layout_source_regions: tuple[LayoutRegion, ...] = ()
    pii_layout_pending_edits: tuple[RedactionSpan, ...] = ()
    #: 来源页使用独占缓存目录时，归并与发布都使用这个唯一的插图引用前缀。
    asset_directory_key: str | None = None
    #: 与上一来源页实际采纳的重叠物理行数；None 表示没有可用的归并决定。
    source_overlap_before: int | None = None
    #: 脱敏前发现的精确来源候选；只保存页序与行号，归并后决定是否告警。
    source_exact_overlap_review: dict[str, int] | None = None
    #: 清洗来源存在未经确认的长重复，模型处理须保留来源并跳过受影响阶段。
    repeat_review_required: bool = False
    #: 引擎已核验的首遍输入字节摘要，侧栏二次识别和派生几何不改变此来源。
    ocr_input_sha256: str | None = None
    #: 本轮 OCR 实际生成的裁图。空表表示没有裁图，另有图片交付机制的输入不提供。
    crop_sha256: dict[str, str] | None = None

    @property
    def artifact_stem(self) -> str:
        """逐页调试文件与插图共用来源身份，普通文件沿用原名。"""
        if self.asset_directory_key is not None:
            return self.asset_directory_key.removesuffix("_OCR")
        return self.image_path.stem

    @property
    def text(self) -> str:
        """读取最近一次处理后的正文，尚未处理的 OCR 页使用原文。"""
        return self.raw_text if self.cleaned_text is None else self.cleaned_text


@dataclass
class MergeResult:
    """两页合并的中间结果"""

    text: str  # 合并后的文本
    overlap_lines: int  # 检测到的重叠行数
    similarity: float  # 重叠区域的匹配相似度


@dataclass
class Gap:
    """内容缺口"""

    after_image: str  # 缺口出现在哪张照片之后（文件名）
    context_before: str  # 缺口前的上下文
    context_after: str  # 缺口后的上下文
    filled: bool = False  # 是否已自动补充
    filled_content: str = ""  # 补充的内容


@dataclass
class MergedDocument:
    """合并后的完整文档"""

    markdown: str  # 合并去重后的 markdown
    images: list[Region] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)


@dataclass
class Segment:
    """文档分段（供 LLM 逐段精修）"""

    text: str  # 分段文本
    start_line: int  # 在原文中的起始行号
    end_line: int  # 在原文中的结束行号


@dataclass
class RefineContext:
    """LLM 精修上下文"""

    segment_index: int  # 当前段序号（从 1 开始）
    total_segments: int  # 总段数
    overlap_before: str  # 与前段重叠的上下文（空字符串表示第一段）
    overlap_after: str  # 与后段重叠的上下文（空字符串表示最后一段）
    #: 重试提示：A-2 选择性重跑时注入的额外指令，提醒 LLM 上一轮具体
    #: 漏掉/错做的事（如"还有 3 处 UI 噪音未清"），空=无重试提示。
    retry_hint: str = ""
    #: PPT 按页精修标记：True 时 build_refine_prompt 选 SLIDE_REFINE_SYSTEM_PROMPT
    #: ——只修格式、保留公式/图片引用，**不做跨页去重**（每页独立，模型只看单页
    #: 无从判断"跨页重复"，强行去重会误删合理重复的标题/页脚）。默认 False=文档分段。
    is_slide: bool = False


@dataclass
class RefinedResult:
    """LLM 精修单段的结果"""

    markdown: str  # 精修后的 markdown
    gaps: list[Gap] = field(default_factory=list)
    truncated: bool = False  # LLM 输出是否因 token 上限被截断


@dataclass
class RedactionRecord:
    """脱敏记录（不含原始 PII 文本）"""

    # "phone"|"email"|"id_card"|"bank_card"|"person_name"|"org_name"
    kind: str
    method: str  # "regex" | "llm"
    placeholder: str  # 替换占位符
    count: int  # 替换次数


@dataclass(frozen=True)
class PipelineWarning:
    """软降级/不完整警告（#96）：i18n code + 参数，前端按 code 翻译渲染。

    后端不再硬编码中文文案（原实现直接塞中文串，无法本地化）。``params`` 值仅
    str/int（可 JSON 序列化、可作 i18n 插值）。向后兼容：DB 里旧任务存的是纯中文串，
    反序列化时包成 ``code="legacy"`` + ``params={"text": 原串}``，前端 legacy 直接显示
    text 不翻译（见 :meth:`from_json_item`），旧任务警告不丢失。
    """

    code: str
    params: dict[str, str | int] = field(default_factory=dict)

    def __hash__(self) -> int:
        """显式哈希：默认 frozen hash 会算 ``params`` dict → ``TypeError``；改用
        ``(code, sorted items)``，与 ``__eq__`` 一致，令实例可入 set / 作 dict key。
        """
        return hash((self.code, tuple(sorted(self.params.items()))))

    def to_dict(self) -> dict[str, object]:
        """→ JSON 可序列化 dict（DB 落盘 / API 载荷统一形态）。"""
        return {"code": self.code, "params": dict(self.params)}

    @classmethod
    def from_json_item(cls, raw: object) -> PipelineWarning:
        """从 DB/JSON 单项还原：``{code,params}`` 新式；裸 str=旧任务 → legacy 包裹。

        非法元素（缺 code / 结构异常）也 legacy 包裹其字符串化，不丢信息、不炸读取。
        """
        if isinstance(raw, dict):
            code = raw.get("code")
            if isinstance(code, str):
                params: dict[str, str | int] = {}
                raw_params = raw.get("params")
                if isinstance(raw_params, dict):
                    for key, val in raw_params.items():
                        # bool 是 int 子类，用户参数不含布尔，一并按 int 收即可。
                        if isinstance(key, str) and isinstance(val, (str, int)):
                            params[key] = val
                return cls(code=code, params=params)
        if isinstance(raw, str):
            return cls(code="legacy", params={"text": raw})
        return cls(code="legacy", params={"text": str(raw)})


@dataclass
class PipelineResult:
    """Pipeline 处理的最终结果"""

    output_path: Path  # 最终 .md 文件路径
    markdown: str  # 最终 markdown 内容
    images: list[Region] = field(default_factory=list)
    gaps: list[Gap] = field(default_factory=list)
    # 软降级警告（#96）：结构化 code+params，前端本地化渲染（见 PipelineWarning）。
    warnings: list[PipelineWarning] = field(default_factory=list)
    redaction_records: list[RedactionRecord] = field(
        default_factory=list,
    )
    doc_title: str = ""  # 文档标题（多文档标识）
    doc_dir: str = ""  # 相对于 task.output_dir 的子目录名（空=根目录）
    # 子文档级错误：process_tree 某个 leaf 失败时用此字段占位；空串代表成功。
    # 允许前端按 doc 粒度展示"部分完成"状态：成功 doc 可正常预览，失败 doc
    # 只展示 error 文本 + 保留 doc_dir 供 resume 跳过。
    error: str = ""
    # 分册渲染页名摘要 → PNG 摘要。历史任务及无渲染步骤的结果没有这份记录。
    preview_pages: dict[str, str] | None = None
    # 本次文档或幻灯片识别的原始页名摘要，不代表派生图或原件摘要。
    page_keys: set[str] | None = None

    @property
    def entity_check_incomplete(self) -> bool:
        """读取任务已记录的实体检查状态，兼容持久化的旧结果。"""
        return any(w.code == "pii_entity_check_incomplete" for w in self.warnings)


@dataclass
class TaskProgress:
    """任务进度"""

    stage: str  # ocr / clean / merge / refine / render
    current: int = 0
    total: int = 0
    percent: float = 0.0
    #: 人类可读文本，服务端默认用简体中文拼，保留给 CLI / 日志 / 老客户端 fallback。
    message: str = ""
    # 并行子目录标识：非空表示这是某个子目录的进度帧（见 process_tree）；
    # 空表示任务级/单目录主进度。前端按该字段分轨渲染。
    subtask: str = ""
    #: 结构化文案 key（i18n 入口）：前端按当前语言渲染，避免服务端写死语言。
    #: 典型值见 pipeline.py 各 report_fn 调用点；空串表示本帧无结构化文案，
    #: 前端 fallback 到 `message` 原文。
    message_key: str = ""
    #: 结构化文案的插值参数（值统一 str，避免 WS JSON 里混 int/float 抖动）。
    message_params: dict[str, str] = field(default_factory=dict)
