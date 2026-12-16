<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: Apache-2.0
-->

# Paddle-only runtime 与模型供应链契约（#46）

本文冻结 Linux production runtime 的 Paddle-only OCR 物料边界。它是
`linux-production-runtime.md` 和 `backend/ocr.md` 的专项事实源，不包含 Windows / WSL 调用、
DeepSeek-OCR-2，也不表示第三方再分发许可、签名或发行物审核已完成。

## 1. 目标与非目标

production prefix 必须在清空 `PYTHONPATH`、Conda 标记、user-site 和调用者 cwd 后，仍能完成：

- Paddle client worker 的 `-B -I` 启动和 `pip check` 等价依赖闭包验证；
- Paddle VL server 的 `-B -I` 启动，不读取宿主 Conda、user-site 或模型 cache；
- basic、structure、VL 三种 pipeline 只使用 prefix 内显式模型目录；
- worker 初始化后回报精确 profile ID、revision 和 manifest digest，readiness 与之逐项比对；
- `runtime-host --verify-install` 在不启动 GPU 的前提下验证两套环境、profile、模型树和顶层 allowlist。

开发入口仍可使用显式 Conda 路径。production 不接受外部 `--paddle-python`、
`--paddle-server-python` 或宿主模型目录，不允许缺物料时联网下载、回退 Paddle 默认模型或读取
`~/.paddlex` / Hugging Face cache。

## 2. Prefix 布局

Paddle runtime 使用固定 release 路径：

```text
<prefix>/
  runtime/
    paddle-client/                 # 固定 /usr/bin/python3.12 创建的离线 venv
    paddle-server/                 # 固定 /usr/bin/python3.12 创建的离线 venv
  libexec/docrestore/
    paddle_ocr_worker.py
  share/docrestore/
    paddle-runtime.json            # 聚合 profile、wheel 与模型逐文件事实源
    models/paddle/
      <artifact-key>/**             # 只读模型工件，不含下载 cache
```

两套 venv 都依赖 `rootfs-system-v1` 的固定 Python 3.12 / stdlib / ELF 契约；不复制 Conda、编译器、
pip、激活脚本、bytecode、tests 或 source map。PaddlePaddle 的显式依赖闭包需要 `setuptools`，因此两套
OCR venv 只按锁定 wheel 集保留其库和 metadata，不保留安装入口。client 与 server 分开，避免 vLLM/torch
依赖和 OpenCV owner 冲突污染轻量 worker。每套环境都由显式、无重复 distribution 的离线 wheel
集合构建，安装时使用 `--no-index --no-deps --no-compile`，随后执行隔离 `pip check`、RECORD owner
审计、固定 Python identity 复核和 staging 绝对路径泄漏扫描。wheel 字节由 profile 与顶层 allowlist
双重绑定；#48 的受控 base/rootfs 负责全量 ELF 结构、interpreter、RPATH/RUNPATH 与 control Python
direct-needed terminal 门，并用 clean-rootfs production import、GPU/Office 验收覆盖 Paddle/torch/vLLM
可选 native 路径，不在 #46 中把宿主扫描结果伪装成发行闭包。

显式 wheel 路径只用于取得输入，不能直接交给 `pip`：否则 wheel 在 metadata/SHA-256 校验后、`pip`
重新打开路径前被同名同版本文件原子替换，会让实际安装字节与 profile/provenance 分离。stager 必须在任何
venv 创建、wheel 安装或 import probe 之前，把 control、client、server 三组 wheel 分别复制进位于 target
同级、权限为 0700 的私有临时目录。复制须从 `O_NOFOLLOW` descriptor 读取，前后 `fstat` 都要求来源为
单链接普通文件且 device/inode/mode/size/timestamp 身份不变；复制过程中计算的 SHA-256 必须等于预检值。
目标使用 `O_EXCL|O_NOFOLLOW` 创建为单链接普通文件，复制后改为只读，并重新解析完整 wheel identity；
filename/name/version/requires-dist/member 集与 SHA-256 任一漂移都失败关闭。三个 `pip` 进程此后只接收
私有快照路径，profile/dependencies 绑定的仍是快照取得时的原始 filename 与字节身份；快照不进入 release
allowlist，成功或失败都必须清理。成功路径必须在原子发布 target **之前**完成并确认快照删除；清理失败时
target 保持未发布，不能形成“输出已经提交、调用方却收到构建失败”的状态。快照取得完成后的外部 source
路径变化不再影响本次构建。

Paddle client 在独立解释器中重排裁图并识别 Markdown 中实际引用的图片。client 的离线
wheel 集须显式包含 `markdown-it-py` 及其依赖，不能借用 control 环境的安装。
staging 在裁剪后的 `-B -I` 客户端启用表格解析，检查公式范围用到的
[围栏规则](https://github.com/executablebooks/markdown-it-py/blob/master/markdown_it/rules_block/fence.py)，
验证同一输入中普通图片会渲染，代码示例里的图片标记仍是文字。开发安装脚本使用与主程序相同的版本范围。

PaddleX 3.7.x 的 vLLM server plugin 在 CUDA 主机上还会硬检查 `xformers` 和
`flash-attn`；只在无 GPU builder 上 import `paddlex` / `vllm` 会错过这个条件分支，不能证明
server 可启动。因此 server wheel 集必须显式包含 `xformers` 和 `flash-attn`，不允许启动时
编译或下载。两者的精确 version / filename / SHA-256 与其他 wheel 一样由
`environments.server.wheels` 绑定；`runtime_versions` 保留用于跨 client/server 握手的核心五项，
不另外复制一份 server-only 锁。staging 在裁剪后必须以 server 的 `-B -I` 解释器：

- 导入 `flash_attn` 及其 `flash_attn_func` / `flash_attn_varlen_func` 公开符号，使 native extension
  和 torch/CUDA 链接错误在 staging 暴露；
- 导入真实启动入口 `paddlex.inference.genai.server`，并显式要求 PaddleX
  `vllm-server` plugin、`xformers` 和 `flash-attn` 都可用。

该探针不调用 GPU kernel，所以可在无 GPU builder 上运行；真实 kernel/计算能力兼容性仍由
Linux GPU 验收负责。

production host 必须显式关闭 vLLM / Hugging Face 使用统计与遥测（至少设置
`VLLM_NO_USAGE_STATS=1`、`VLLM_DO_NOT_TRACK=1`、`DO_NOT_TRACK=1` 和
`HF_HUB_DISABLE_TELEMETRY=1`）。这既禁止离线运行时尝试外联，也避免 vLLM 的后台统计线程绕过已声明
的 XDG/cache 根，向 passwd `HOME` 写入 usage 文件。项目约束不允许通过改写 `HOME` 掩盖这类第三方
行为；隔离验收须使用不可写或不存在的 HOME，并证明启动日志没有统计线程写入失败。

control 环境中的 LiteLLM 也必须使用随 wheel 交付的本地 model-cost 映射，固定
`LITELLM_LOCAL_MODEL_COST_MAP=True`。该变量既要由 `runtime-host` wrapper 在 Python import 前设置，
也要进入 host 的显式 production 环境，不能等 LiteLLM 已尝试访问远端映射后再由 E2E 命令临时注入。

host 不得把自己的完整环境复制给 Paddle worker 或 vLLM server。两者共用 production 子进程环境
白名单：只保留 host 已固定的 runtime/storage/cache/config/temp roots、离线与遥测开关、CUDA 选择、
loopback `NO_PROXY` 以及必要 locale；`PATH` 固定为 `/usr/bin:/bin:/usr/sbin`。API token、云端 provider
key、`HTTP_PROXY` / `HTTPS_PROXY` / `ALL_PROXY`、`CC` / `CXX`、Python/Conda 激活项和动态加载器注入
不得下传。`NO_PROXY` / `no_proxy` 在子进程中重新固定为 loopback 集合，不能借“保留本机代理配置”
把调用方内部域名或凭据一并传入第三方 OCR 进程。

server 还必须经 prefix 内固定的 `libexec/docrestore/paddle_server_bootstrap.py` 启动。这不是另一份
PaddleX 实现：bootstrap 在任何第三方 import 前清除 `LD_AUDIT`、`LD_LIBRARY_PATH` 与
`LD_PRELOAD`，并安装覆盖整个 server 进程生命期的精确写保护：后续 `os.environ` /
`os.environb` 赋值与直接 `os.putenv` 对这三个键的写回都被丢弃，其他环境键保持标准
Python 语义；之后才导入上游 server 并把原始 argv 原样交给 `server.main`。这个进程内第二道
边界不能被 host spawn 前的白名单替代：OpenCV loader 会在更晚的 `cv2` 导入时为尚未存在的
`multiprocessing` / `resource_tracker` / EngineCore 子进程重新写入 `LD_LIBRARY_PATH`。stager 只能从
已快照并通过 RECORD owner/hash/size 校验的 docrestore control wheel 安装树复制 bootstrap，再以独立
`server-bootstrap` 角色纳入 manifest；host 只能绑定这一 prefix 内路径。不得修改第三方 wheel，也
不得改写 model/backend/host/port 参数。

client 也不能只导入顶层 `paddleocr` / `paddlex`；这两个包存在 lazy import，顶层成功不代表
三种 pipeline 的 plugin 与内置配置完整。裁剪后的 client `-B -I` 探针必须显式要求
PaddleX extras `ocr`、`ocr-core`、`genai-client` 全部可用，导入 `PaddleOCR`、
`PPStructureV3`、`PaddleOCRVL` 三个真实类，并通过 `paddlex.inference.load_pipeline_config`
加载 `OCR`、`PP-StructureV3`、`PaddleOCR-VL-1.6` 三份内置配置且核对
`pipeline_name`。这一探针不构造 pipeline、不读模型也不联网；真实模型构造仍由 worker
的 profile 握手完成。

通用发行裁剪会删除各 distribution 的 `test` / `tests` 开发目录，但 NumPy 把
`numpy._core.tests._natype` 作为 `numpy.testing` 的运行时导入；vLLM OpenAI server 注册链经
SciPy 会触发该导入。server 环境因此只额外保留精确子树
`numpy/_core/tests/**`；不保留 NumPy 其他 tests，也不保留任何其他 distribution 的同名目录。
该子树每个文件仍必须由 NumPy `RECORD` 唯一归属，并通过普通文件类型、hash/size 与
顶层 allowlist 审计。裁剪后的 server 探针必须实际导入 `numpy.testing` 和
`vllm.entrypoints.openai.api_server`，只导入 `vllm` 顶层包不足以覆盖这条链。

`flash-attn 2.8.2` wheel 还会在 `site-packages` 顶层安装独立的 `hopper/**` 开发树，其中包含
benchmark、test、kernel 生成和二次构建脚本；production server 不执行或导入该顶层包。stager 只在
Paddle server 环境中裁剪这一棵精确路径，不能按 `test*.py` / `benchmark*.py` basename 扩大到
`flash_attn/utils/testing.py` 等运行时代码，也不能改写上游 wheel 后把新字节冒充原锁定输入。裁剪前
必须确认 `hopper/**` 每个普通文件都由 direct `flash-attn` distribution 的唯一 `RECORD` owner 声明，
逐项核对非空 hash/size；任一未登记文件、其他 distribution owner、symlink 或特殊文件都失败关闭。
通过验证后先原子移除该 `RECORD` 的精确行，再删除整棵目录，最后重新执行物理文件唯一 owner 与全部
`RECORD` 目标存在性复核。

wheel 身份只读取归档根的唯一 `*.dist-info/METADATA`。setuptools、Ray 等合法 wheel 可在自身包目录中
携带 vendored `*.dist-info/METADATA`；这些嵌套 metadata 是该 wheel 已绑定内容的一部分，不能被误判为
第二个安装 distribution，也不能替代根级 owner 身份。其许可证子树仍须保留，并由外层 direct
distribution 的 `RECORD` 以唯一 owner、非空 hash/size 逐文件绑定；嵌套 metadata 自身不要求伪造第二份
`RECORD`。根级 metadata 缺失或重复仍必须失败关闭。

NVIDIA CUDA wheels 会共同声明同一个 `site-packages/nvidia/__init__.py` namespace marker。stager 只对
这一条固定路径和名称匹配 `nvidia_*_cu12` 的 direct distributions 做确定性规范化：所有 RECORD 行必须
同时具备相同的非空 hash/size，且逐项匹配最终普通文件；随后按 dist-info 路径排序保留唯一 owner，并从
其余 RECORD 精确删除该行。任何其它多 owner、任一内容身份差异或宽泛 namespace 共享仍失败关闭。

隔离导入可能让第三方包把自身 vendored 目录追加到 `sys.path`；distribution 等价检查不得随后对整个
可变 `sys.path` 做枚举，否则 vendored metadata 会覆盖已安装的真实版本。builder、host 与 worker 都只
从当前固定解释器的 `purelib` / `platlib` 根枚举 direct distributions，再与 profile 精确比对。

构建完成但仍由构建账号所有的 prefix 只允许执行 `--verify-install`，不能直接 `serve`。production
serve 必须使用非 root 专用账号，并在产生可写 roots 前证明：prefix 到文件系统根的父目录链不可由该
账号写入；prefix 全树每个目录和普通文件都不归该 UID 所有、该账号无写权限；每个普通文件链接数为
1。这样同一账号的其它进程不能在 manifest/profile 校验后替换 worker、interpreter、模型或配置，
也不能通过外部 hardlink 改写已验证字节。此门禁不替代 #48 的只读 mount/rootfs 验收，但不能仅靠
部署文档假设省略。

## 3. 聚合 profile

顶层 `runtime-manifest.json.models` 只声明一个 required Paddle profile：

```json
{
  "engine": "paddle",
  "id": "docrestore-paddle-suite",
  "revision": "paddleocr-3.7.0-v2",
  "manifest_digest": "<sha256-of-paddle-runtime.json>",
  "required": true
}
```

一个 profile 是本次制品可运行的完整 Paddle 能力集合，不等同于单个权重目录。
`manifest_digest` 是 `paddle-runtime.json` 最终稳定 UTF-8 字节的 SHA-256；该文件自身同时被顶层
`files` allowlist 绑定。readiness 继续使用现有单 engine / 单 required model 握手，不为每个请求动态
改写身份。

当前 aggregate profile 身份也是固定供应链常量：control schema、stager、CLI 与 host 共用
`PADDLE_PROFILE_ID="docrestore-paddle-suite"`、
`PADDLE_PROFILE_REVISION="paddleocr-3.7.0-v2"`，不得只检查调用方输入是安全 label。为兼容既有自动化，
CLI 继续保留两个显式参数，但只接受上述唯一值；非固定值必须在创建 target 前失败。独立 worker 不导入
control package，须复制同一常量并同时核对调用参数、profile 内容与固定值，不能让顶层 manifest、profile
和 worker 对任意自洽 label 形成伪 canonical 身份。

`paddle-runtime.json` 使用严格 schema，至少包含：

- profile 的 `id`、`revision` 和固定 capabilities：`basic`、`structure`、`vl`；
- client/server 固定相对 interpreter、每个离线 wheel 的 filename/name/version/SHA-256；
- PaddlePaddle、PaddleOCR、PaddleX、vLLM、torch 的预期运行时版本；server-only 的
  `xformers` / `flash-attn` 版本与字节身份以 `environments.server.wheels` 为唯一锁；
- VL artifact、server registry 名与 client pipeline version；首版只接受
  `PaddleOCR-VL-1.6`、`PaddleOCR-VL-1.6-0.9B` 与 `v1.6` 这一组固定映射；
- `artifacts[]`：artifact key、模型 ID、上游不可变 revision、固定 release path、整树算法与 digest、
  文件数和普通文件总字节；
- `slots`：pipeline 构造参数到 artifact key 的唯一映射。

artifact key、模型 ID、revision 和相对路径必须稳定排序且唯一。模型树使用
`sha256-model-tree-v1`：按 UTF-8 POSIX 相对路径排序，为每个普通文件拼接
`path NUL 0644 NUL size NUL sha256 LF` 后计算 SHA-256；builder 同时把交付文件规范为 0644，避免
source umask/group-write 位影响可复现性。模型来源不得包含 symlink、特殊文件、
`__pycache__`、bytecode、`.git`、下载 cache、锁文件、客户数据或未列入输出的额外文件。

整树摘要只能证明“复制后的字节与 profile 相同”，不能证明 profile 把 Git LFS pointer 或错误模型
当成了权重。当前 profile 进一步固定八个上游 revision，必须是下表中的小写 40 位 commit ID；
builder、host 和 worker 都按同一 key → ID → revision 映射核对，不能接受调用方自报的其它 label：

| Artifact key | 模型 ID | 固定 revision |
|---|---|---|
| `canvas-text-detection` | `PP-OCRv5_mobile_det` | `0d63e78e2b680928f6b1747d76a08db6e645efb7` |
| `canvas-text-recognition` | `PP-OCRv5_server_rec` | `b26c3587fda8da3c8ec0ce357214b4d661ff1558` |
| `doc-unwarping` | `UVDoc` | `16c3f0ea9c2f0c6a57e24160f7eeaa7574613fa3` |
| `structure-layout` | `PP-DocLayout_plus-L` | `aa52b8528c84f9b1a34ac3a88fe0e576edb9d11d` |
| `text-detection` | `PP-OCRv6_medium_det` | `8e0f56fb2ef86b461d99cfc7ac5c137738985f61` |
| `text-recognition` | `PP-OCRv6_medium_rec` | `e5a92bcbc5cc1b494628e458d267778f0704fd7c` |
| `vl-layout` | `PP-DocLayoutV3` | `759fee3ee5c7f6038d721b0932fbac806ea39040` |
| `vl-recognition` | `PaddleOCR-VL-1.6` | `676e2aad67375fec9c7dcc9740babec7a0d0d110` |

每个普通模型文件都要先检查 Git LFS pointer：首行精确为 Git LFS v1 的 `version` 声明即失败，不能依赖
扩展名、文件大小、`.gitattributes` 或后续 `oid` / `size` 行是否完整。这样损坏或扩展过的 pointer 也不能
通过整树摘要被固化成“有效权重”。

七个 Paddle inference artifact（除 `vl-recognition` 外）都必须在目录根包含非空的
`inference.yml`、`inference.json`、`inference.pdiparams`。YAML 使用 safe loader 并拒绝重复 mapping key，
control 环境必须把 `PyYAML` 声明为直接依赖，不能依靠 OCR wheel 或其他依赖碰巧传入 parser。
`Global.model_name` 必须与固定模型 ID 相同；两个 layout 模型还要求 `arch=DETR`，detector 要求
`PostProcess.name=DBPostProcess`，recognizer 要求 `PostProcess.name=CTCLabelDecode` 且
`character_dict` 是非空字符串数组。`inference.json` 同样拒绝重复 key，并要求
`base_code.magic=pir`、`program.regions` 是非空数组；参数文件必须是非空普通文件。

`vl-recognition` 必须包含 `inference.yml`，其中 `Global.model_name` 精确为 server registry 名
`PaddleOCR-VL-1.6-0.9B`；还必须包含并交叉核对以下运行时身份：

- `config.json` 的 `architectures=["PaddleOCRVLForConditionalGeneration"]`、
  `model_type=paddleocr_vl`，以及指向 `configuration_paddleocr_vl.py` 和
  `modeling_paddleocr_vl.py` 的固定 `auto_map`；
- `tokenizer_config.json`、`processor_config.json`、`preprocessor_config.json` 的固定
  `processor_class` / `auto_map` / `image_processor_type`，以及对应的
  `processing_paddleocr_vl.py`、`image_processing_paddleocr_vl.py`；
- 非空的 `tokenizer.json` 与 `tokenizer.model`，前者必须声明非空 BPE vocab；
- 单文件 `model.safetensors`，或 `model.safetensors.index.json` 的非空 `weight_map` 所引用的全部相对
  `.safetensors` 分片。分片名不写死，但不得逃逸模型根；每个权重文件都要验证 safetensors header
  长度、JSON object 和至少一个非 metadata tensor，不能只按后缀或文件大小判断。

上述内容身份检查必须在 builder 复制输入时、host `--verify-install` / serve 前及 worker 构造 pipeline
前三处执行；任一处失败都不能生成或接受新的 tree digest。

## 4. 固定能力槽位

当前 Paddle-only profile 必须完整提供下列槽位；同一 artifact 可以被多个槽位复用：

| 槽位 | 使用位置 | 预期模型 |
|---|---|---|
| `canvas_text_detection` | 画布前置文字行检测 | `PP-OCRv5_mobile_det` |
| `canvas_text_recognition` | 画布前置文字行识别 | `PP-OCRv5_server_rec` |
| `basic_text_detection` | `PaddleOCR.text_detection_model_dir` | `PP-OCRv6_medium_det` |
| `basic_text_recognition` | `PaddleOCR.text_recognition_model_dir` | `PP-OCRv6_medium_rec` |
| `structure_layout` | `PPStructureV3.layout_detection_model_dir` | `PP-DocLayout_plus-L` |
| `structure_text_detection` | `PPStructureV3.text_detection_model_dir` | 与 basic detector 复用 |
| `structure_text_recognition` | `PPStructureV3.text_recognition_model_dir` | 与 basic recognizer 复用 |
| `vl_layout` | `PaddleOCRVL.layout_detection_model_dir` | `PP-DocLayoutV3` |
| `vl_recognition` | server `--model_dir` | `PaddleOCR-VL-1.6` |
| `doc_unwarping` | structure/VL `doc_unwarping_model_dir` | `UVDoc` |

生产文档的画布前置使用 `structure_layout`、`canvas_text_detection`、
`canvas_text_recognition`、`vl_layout` 四个槽。两种前置行模型沿用经过真实文档对照的 v5，
原有 basic 和 structure 能力继续使用 v6。控制 wheel 携带前置、核验及独立 Paddle worker。
前两个入口在 control 环境运行，worker 在 profile 的 client 解释器运行。每轮核对 profile
与模型树摘要，并在清单中记录实际推理的模型文件摘要。

从 v1 升级时，按表中 revision 准备两份干净模型目录，用 staging 的 `--paddle-model`
参数加入 `canvas-text-detection` 和 `canvas-text-recognition` 两项，使用新版 control wheel
与 VL worker 重建 prefix，执行 `runtime-host --verify-install`。新 host 与 worker 要求
`paddle-runtime.json` schema 2 和 profile revision v2。缺少任一前置行模型都会使校验失败。

构造 pipeline 时必须同时传显式 `*_model_name` 和 `*_model_dir`。即使
`paddle_use_doc_unwarping=false`，profile 仍携带 UVDoc，保证请求切换该功能不会触发下载。
server 必须使用 profile 的 `vl_recognition` 路径启动；只传 `--model_name` 不满足生产契约。
首版 profile 同时固定 `server.model_name="PaddleOCR-VL-1.6-0.9B"`、
`server.pipeline_version="v1.6"`，且 `vl_recognition` artifact ID 必须为
`PaddleOCR-VL-1.6`。artifact 上游 ID 与 PaddleX server registry 名不是同一字符串；builder、host 和
worker 必须按固定映射逐项核对这组三元组，不得用字符串相等替代映射校验。host 只能把已验证
profile 的 `pipeline_version` 传给 client，不能沿用代码默认值或从模型名猜测。任一模型名、artifact ID
或 pipeline version 不一致都必须在 pipeline 构造前失败，不能以 aggregate profile 身份进入 ready。

## 5. 双重校验与握手

控制面在 serve 前加载 profile，完成 schema、profile digest、固定路径、逐模型树摘要、两套 interpreter
和 wheel 版本验证。Paddle worker 收到 profile 路径和顶层期望身份后，必须独立完成相同的 profile
字节摘要、模型树与槽位校验，再构造 pipeline；不得只把父进程传入的字符串原样回显。

worker 只有在目标 pipeline 实际构造成功后才返回：

```json
{
  "runtime_versions": {
    "paddlepaddle": "...",
    "paddleocr": "...",
    "paddlex": "...",
    "model_id": "docrestore-paddle-suite",
    "model_revision": "paddleocr-3.7.0-v2",
    "model_manifest_digest": "..."
  }
}
```

任一 package 版本、profile 身份、文件 hash、槽位、路径或 pipeline 能力不匹配都以稳定失败码结束
warmup，readiness 保持 503；不得回退 basic、默认模型、宿主 cache 或其他 OCR provider。retry/resume
只保留业务字段，interpreter、worker、profile、server model dir 和 allowlist 必须从当前 production
runtime 重新绑定。首次 worker 已初始化、但顶层 `mark_ready` 拒绝其 profile/model 身份时，也必须在同一
失败路径立即锁存当前 `EngineManager` 为不可服务并关闭该 worker/server；后续业务请求不得复用或重新拉起
这套已被 runtime 拒绝的身份。

VL server 的“就绪”不能只等价为 TCP 端口可连接。production 在 spawn 前必须确认目标 loopback
端口可独占绑定，避免把预先存在的 listener 当成本轮 server；spawn 后每轮同时确认受管子进程仍存活，
并以受限大小的 HTTP 请求读取 `/v1/models`。只有响应为 200、schema 为 OpenAI models list 且
`data` 中唯一模型 ID 精确等于 profile 的 `server.model_name` 时才算就绪。错误 listener、错误模型、
畸形或超限响应都必须 fail-closed。Linux host 还必须把 `/proc/net/tcp` 中精确
`127.0.0.1:<port>` 的唯一 LISTEN socket inode 与 spawn 时建立的独占进程组 fd 集合相交验证；
“受管进程仍活着”和“另一个 listener 回显公开模型 ID”不能拼接成同一实例的成功证据。任何一项不符
都不得进入 worker 构造与 readiness 200。

ready 不是一次性启动快照。production host 在 ready 后持续核对 client worker 与受管 VL server
进程仍存活；任一进程退出时把 runtime 置为 `OCR_RUNTIME_UNAVAILABLE` 并返回 readiness 503，要求
重启 host 后重新完成完整物料与模型握手。业务请求的快速复用路径也必须检查同一存活条件，不能把已死
进程对应的 Python 对象继续当作 ready。

合法 pipeline 切换也不能沿用旧的 readiness 200。`EngineManager` 必须在取得 GPU 锁、即将拆除旧
worker/server 的同一同步边界通知 runtime：顶层 runtime、Paddle component 与 required model 立即进入
`starting`，readiness 返回 503；不能依赖秒级健康轮询事后发现，否则短切换仍存在假 200 窗口。新
worker/server 完成同一 profile 握手后，由同一切换接口携带实际 `runtime_versions` 同步重新
`mark_ready`；切换失败则同步进入 `OCR_RUNTIME_UNAVAILABLE`。周期 monitor 只负责捕获切换之外的意外
进程死亡，不承担正常切换状态机。失败通知自身只能 best-effort：observer 异常须以 production 稳定码
记录，不能覆盖原始 initialize/cleanup 异常或 `CancelledError`；随后 monitor 仍会把未恢复的 runtime
收敛为 unavailable。

同一契约必须覆盖 Paddle worker 自己发起的生命周期重建，包括达到 `paddle_restart_interval` 的计划
重启、OCR 响应超时后的重试、响应超限以及 resync 失败后的兜底重启。worker teardown 前同步通知
`starting`，新进程完成独立 profile/版本握手后携带实际 `runtime_versions` 恢复 `ready`，任一步失败则
best-effort 通知 unavailable；`EngineManager.is_switching` 在整个内部重启期间也必须为真，使死亡 monitor
不会把合法重启永久误判为 failed。不得用关闭计划重启来绕过该状态边界。

## 6. 构建与验收边界

builder 输入必须全部位于显式 source root：control wheels、client wheels、server wheels、frontend、
worker/config，以及每个模型的 source directory + ID + immutable revision。构建时生成 profile，禁止把
source 绝对路径或下载 metadata 写入产物。两套相互独立的 source/target 构建必须生成相同逐文件
manifest 和 profile digest。

发布候选验收分两层：

1. 无 GPU：真实 wheel 离线构建、两套 `-I` import/metadata probe、`pip check`、profile/模型整树校验、
   空 cwd `runtime-host --verify-install`、prefix 启动前后不变和日志 sentinel；
2. Linux GPU：文档 VL、代码 basic、PPT VL 三模式真实 upload → task → preview → Markdown/对应 Office
   导出，覆盖正常关闭、初始化失败、任务失败和强制终止后的端口/worker/GPU/孤儿检查。

本机 RTX 4070 SUPER 只支持 Paddle `gpu_balanced` 目标；DeepSeek-OCR-2 不属于本 profile。
正式外发须核对 PaddleX 的 `aistudio-sdk` 许可、模型再分发、CUDA/NVIDIA 物料、SBOM/notices、
签名与真实安装包。技术上的内部 prefix 通过不能替代这些核对。
