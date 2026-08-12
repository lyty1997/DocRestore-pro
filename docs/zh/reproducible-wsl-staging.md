<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# 可复现 WSL rootfs 与内部 artifact 契约

> 状态：issue #48 的 Linux 构建事实源。本阶段只在 Linux 上生成供内部审计的现代 `.wsl` 输入，
> 不实现或调用 PowerShell、`wsl.exe`、注册表、Windows launcher、安装/卸载，也不声称完成 Windows
> 导入或实机验收。artifact 必须标记 `internal-only`；商业发行门 `C0` 关闭前不得对外发布或交付。

## 1. 上游与规范基线

本构建只整体消费已经通过 #46 `verify_runtime_manifest()` 的 Linux runtime prefix，不回到源码树、wheel、
frontend 源码或 worker 源码补件。prefix 的路径、文件集合、mode 和 SHA-256 仍以
[Linux 生产运行时契约](linux-production-runtime.md) 为准。

微软当前的[自定义 WSL 发行版指南](https://learn.microsoft.com/windows/wsl/build-custom-distro)定义了
WSL 2.4.4+ 的现代格式：`.wsl` 是以 rootfs 根为 archive 根的 tar，推荐使用 gzip；发行版应携带
`/etc/wsl.conf` 与 `/etc/wsl-distribution.conf`。指南还明确要求两份配置为 `root:root`、`0644`，
包含 UID 0 的 root 用户，不携带 `/etc/resolv.conf`、kernel 或 initramfs，且 `/etc/shadow` 不得含密码
hash。`.wsl` 双击路径要求 `oobe.defaultName`。

微软的 [`wsl.conf` 设置文档](https://learn.microsoft.com/windows/wsl/wsl-config)确认 `[automount]`、
`[interop]`、`[user]` 与 `[gpu]` 均为 per-distribution 配置。本文沿用
[Windows/WSL2 产品架构](windows-wsl2-product-architecture.md) §6 的最小托管配置，不启用 systemd、
OOBE、快捷方式或 Windows Terminal profile。

微软文档给出的归档命令是兼容性建议，不是安全解包器。构建器不得对不可信 tar 调用 `extract()`，也不得
依赖 GNU tar 的宿主路径行为；所有 member 必须先经过本文的路径、类型与链接图校验。

## 2. 显式输入与输出

一次构建的全部输入必须显式给出：

1. `source_root`：无 symlink 的绝对来源根；base tar、provenance JSON 和 notice 文件均位于其中；
2. `base_rootfs`：干净、固定版本和 SHA-256 的 tar 或 gzip tar，不接受在线下载或隐式容器 tag；
3. `runtime_prefix`：独立的 #46 prefix，完整验证后才允许 overlay；
4. `provenance`：逐输入文件来源与许可证、技术组件、notice 和额外泄漏哨兵；
5. `artifact_version`、`architecture` 与 `source_date_epoch`；
6. 不存在或为空的绝对 `target` 目录。

成功输出是一个原子完成的内部 artifact 目录：

```text
<target>/
├── DocRestoreProRuntime.wsl
├── artifact-inventory.json
├── sbom.cdx.json
├── notices-input.json
├── notices/**
└── INTERNAL-ONLY.txt
```

`.wsl` 内还包含 `/usr/share/docrestore/INTERNAL-ONLY.txt`，避免 artifact 离开 sidecar 后失去发行限制。
输出不含签名、EULA、外部下载 URL、Windows 安装脚本或发布元数据。

## 3. Provenance 输入 schema

首版 `provenance` 使用严格 JSON object，重复 key、额外字段、绝对路径和未声明文件均失败：

```json
{
  "schema_version": 1,
  "files": [
    {
      "scope": "base-rootfs",
      "path": "usr/bin/example",
      "sha256": "64-lowercase-hex",
      "source": "debian:example",
      "version": "1.2.3-1",
      "license": "GPL-3.0-or-later"
    },
    {
      "scope": "runtime-prefix",
      "path": "bin/runtime-host",
      "sha256": "64-lowercase-hex",
      "source": "docrestore-runtime-prefix",
      "version": "1.0.0",
      "license": "LicenseRef-DocRestore-Commercial"
    }
  ],
  "components": [
    {
      "bom_ref": "pkg:generic/example@1.2.3-1",
      "type": "library",
      "name": "example",
      "version": "1.2.3-1",
      "source": "debian",
      "licenses": ["GPL-3.0-or-later"],
      "sha256": "64-lowercase-hex"
    }
  ],
  "notices": [
    {
      "path": "notices/example.copyright",
      "target": "example.copyright",
      "sha256": "64-lowercase-hex",
      "source": "debian:example",
      "version": "1.2.3-1",
      "license": "GPL-3.0-or-later"
    }
  ],
  "leak_markers": ["fixture-secret-sentinel"]
}
```

`files` 必须精确覆盖 base tar 和 prefix 的每个非目录 member；被 overlay 替换的 base 文件也必须登记和
扫描，不能靠“最终看不见”隐藏未审输入。regular file 的 SHA-256 基于内容，symlink 基于 link target
字节，hardlink 基于最终普通文件内容。`notices` 至少一项，路径锚定 `source_root`，同时进入外层
`notices/` 和 rootfs `/usr/share/docrestore/notices/`。`components` 是生成技术 SBOM 的显式事实输入，
不从文件名或本机构建环境猜许可证。

该 schema 是 #47 逐文件审计的输入，不代表许可证已获批准。无法给某个文件回答 source、version、license
时，构建必须失败，不能填 `unknown` 后继续。

## 4. Base tar 安全读取

构建器只流式读取 member 内容到私有临时平面文件，不把 base tar 按其路径解包到宿主文件系统。读取规则：

- member 名必须是规范、相对、UTF-8 POSIX 路径；拒绝 `..`、反斜杠、控制字符、重复路径和绝对路径；
- 只接受 directory、regular file、symlink 与 hardlink；拒绝 block/char device、FIFO、socket、稀疏文件
  和未知扩展类型；
- symlink 可指向 guest root 内的绝对或相对目标，但词法解析不得越过 guest root；
- hardlink 只能指向 archive 内最终可解析的 regular file；拒绝绝对/越界目标、缺失目标和循环；
- 任一 member 的祖先若是 symlink、hardlink 或 regular file即失败，避免解包次序造成 link traversal；
- 限制 member 数量与展开后总字节数，防止 archive bomb；展开后总字节按最终会写入 `.wsl` 的每个
  regular 路径分别计费。由于构建器会把 base hardlink 物化为普通文件，每个 hardlink 路径都必须按其
  最终目标的完整大小重复计入，且在 fixed overlay 覆盖任何 base 输入前完成上限校验；
- 整个输入（包括随后被 overlay 替换的文件）先完成 provenance、泄漏与 WSL 禁止项检查。

构建器绝不把 device/FIFO “复制成普通文件”，也不执行 archive 内脚本、package manager 或 maintainer
hook。

## 5. 固定 overlay 与 rootfs 契约

overlay 是代码内固定 allowlist，不接受任意 `source:target` 参数：

```text
/opt/docrestore/releases/<artifact_version>/   # 完整 #46 prefix
/opt/docrestore/current -> releases/<artifact_version>
/etc/wsl.conf
/etc/wsl-distribution.conf
/etc/passwd、/etc/group、/etc/shadow（及已有 /etc/gshadow）
/home/docrestore/
/var/lib/docrestore/{db,tasks,inputs,outputs,models,config}/
/var/cache/docrestore/
/var/log/docrestore/
/run/docrestore/
/usr/share/docrestore/notices/**
/usr/share/docrestore/INTERNAL-ONLY.txt
```

固定用户为 `docrestore`，UID/GID 均为 `1000`，home 为 `/home/docrestore`，shell 为 `/bin/sh`，不加入
`sudo` 或其他附加组。base 必须包含名称为 `root` 且 UID 为 `0` 的用户；UID/GID 1000 已被其他身份占用
时失败。所有 shadow 密码字段只能为空或使用锁定标记，发现 hash 立即失败。

`/etc/wsl-distribution.conf` 固定为：

```ini
[oobe]
defaultUid=1000
defaultName=DocRestoreProRuntime

[shortcut]
enabled=false

[windowsterminal]
enabled=false
```

`/etc/wsl.conf` 固定为：

```ini
[automount]
enabled=false
mountFsTab=false

[interop]
enabled=false
appendWindowsPath=false

[user]
default=docrestore

[gpu]
enabled=true
```

微软建议 shortcut 启用时同时提供 icon；本 artifact 明确禁用 shortcut，因而不夹带未审 `.ico`。首版不
启用 systemd，也不生成 OOBE command。

## 6. 确定性元数据

`.wsl` 使用 PAX tar + gzip level 9。归档条目按规范路径排序，gzip filename 为空，gzip/tar mtime 均为
显式 `source_date_epoch`，不写本机用户名、组名或构建路径。所有 base 与 prefix 内容规范为数字
`root:root`；仅 `/home/docrestore`、六个 `/var/lib/docrestore` 数据目录、cache、log 与 run 目录使用
`1000:1000`。

mode 使用固定函数：directory `0755`，原本可执行的 regular file `0755`，其他 regular file `0644`，
symlink `0777`；`/root`、shadow 文件与 docrestore 可写目录使用更严格 mode，`/tmp`、`/var/tmp` 保留
`01777`。setuid/setgid 位不会从 base 输入继承。

相同输入字节、版本、architecture、epoch 和 builder/tool 版本必须产生逐字节相同的 `.wsl` 与 sidecar。
构建输出记录 base tar hash、runtime manifest hash、直接参与解析/验证的 builder 模块源码组合 hash、
Python/zlib 版本和规范化参数；技术 SBOM 的 builder component 绑定同一 hash。工具链发生变化时应视为
新构建输入，不把跨工具链压缩差异解释成 payload 等价。

## 7. Inventory、SBOM 与 notices

`artifact-inventory.json` 记录 `.wsl` 的 SHA-256/大小，以及 rootfs 每个 member 的规范 path、type、
SHA-256、size、uid、gid、mode、mtime、source、version、license；generated overlay 使用固定 builder
来源和商业 LicenseRef。它还记录 SBOM、notice sidecar 与双重 internal-only marker 的 hash，但不递归
登记自身。

`sbom.cdx.json` 是 CycloneDX JSON 风格的技术骨架：固定 `bomFormat`、`specVersion`、由规范输入计算的
确定性 serial number、artifact metadata 和显式 `components`。它用于后续审计和工具导入，不声称已经是
完整或合规批准的 SBOM；`docrestore:sbom-status=technical-skeleton` 与 `c0-approved=false` 必须保留。

`notices-input.json` 和 `notices/**` 是 #47 的审计输入。notice 字节与 provenance 声明的 hash 必须一致，
不得自动从网络、宿主 `/usr/share/licenses` 或包名猜取。

## 8. 泄漏门禁与发行状态

路径门禁至少拒绝源码控制目录、内部设计、tests/benchmark、`test_images`、source map、bytecode、debug
符号、package manager/build cache、离线安装包、凭据和私钥路径。内容门禁扫描 private-key header、内联
source map、构建绝对路径和 provenance 提供的精确 sentinel；内联 source map 按指令名与 `data:`
大小写无关、`=` 两侧 ASCII 空白等价的语义识别，普通外部 `.map` 引用不应误报。命中时只报告稳定原因，
不回显 secret。路径判断须检查全部复合 suffix：任一独立 `.map` 段都属于 source map，即
`.js.map.gz`、`.css.map.br` 和大小写变体即使外层还有压缩扩展名也必须拒绝。
rootfs builder 自身随 DocRestore wheel 安装进入 runtime prefix，同样属于被扫描内容；默认签名不得以连续
字节出现在任何会被 wheel 打包的源码中，也不得为规避自命中而跳过 builder 或其他单个文件。无 GPU 门禁
必须覆盖实际安装后的 DocRestore package tree，证明完整 prefix 扫描不会被扫描器自己的规则阻断。

构建结束后重新读取 `.wsl` 并验证：member 集与 inventory 一致、配置/marker 字节正确、没有
`/etc/resolv.conf`、kernel/initramfs、危险类型或链接逃逸。只有这一复核通过才原子完成 target。

此门禁不替代[商业发行边界](commercial-boundary.md) §7–§8：当前依赖/模型许可证、正式 EULA、完整
SBOM、签名和真实安装包复核仍未完成，`C0` 保持关闭。CLI 不提供 publish、push、sign、install、import
或 unregister 子命令。

## 9. Linux 验收与明确遗留

每次无 GPU 构建至少执行：

- 恶意 tar 的 traversal、device/FIFO、hardlink/symlink escape 和 archive bomb 失败用例；
- hardlink 物化后的逐路径逻辑展开量超过上限时失败，即使 tar 中唯一 regular payload 本身没有超限；
- 缺 root、密码 hash、`resolv.conf`、kernel/initramfs、provenance 缺口和泄漏 sentinel 失败用例；
- 内联 source map 的大小写、空白及跨流式读取边界变体失败，普通外部 source map 引用通过；
- `/usr/bin/python3.12`、`/usr/bin/python3` symlink、stdlib 投影、ELF identity 或 architecture/machine
  任一不匹配的失败用例；
- prefix 篡改、任意 overlay、非空 target 和 symlink 输入 fail-closed；
- 实际安装后的 DocRestore package tree 全文件泄漏扫描通过，且不为 builder 源码设置扫描例外；
- 两个不同绝对 `source_root`、prefix 与 target 的独立构建逐文件 hash 完全一致；
- `.wsl` 重开验证固定配置、用户、权限、marker、inventory、SBOM 和 notices。

从该 rootfs 在干净 Linux 环境运行 #46 host/OCR/Office 的 smoke 仍需真实完整 base rootfs、锁定依赖和 GPU/
Office 物料；本模块的确定性 fixture 不替代该验收。Windows `.wsl` 安装、导入、localhost/GPU、启动、
保留数据/完整删除卸载和 Windows 生命周期证据明确留给 W3/W5，在 Windows 设备就绪前不得标记通过。

#46 的 `runtime/control` 仍由 `venv --copies` 生成，但已通过 `rootfs-system-v1` 把外部 base 依赖变成冻结
契约。rootfs builder 在 overlay 前严格加载 `runtime-dependencies.json`，核对 prefix 内 control executable
与四字段 `pyvenv.cfg`，再直接在未解包的 base member 图上交叉验证固定 `/usr/bin/python3.12`、
`/usr/bin/python3 -> python3.12`、Python metadata 与 artifact architecture、stdlib 规范投影，以及 ELF
interpreter/`DT_NEEDED` 的 terminal path/hash/size/mode。仅通过 prefix manifest 或只存在同名系统文件均
不能放行。

该契约只闭合控制面 Python；Paddle/DeepSeek 解释器、模型、Office、GPU driver 与完整系统 ABI 仍需真实
物料和 Linux smoke。确定性 fixture 只证明交叉验证与产物性质，不能据此宣称形成可运行发行版。

#46 的收口 prefix 明确删除 `pip`/`setuptools`；production API 已把 `POST /api/v1/ner/setup` 固定为
`NER_SETUP_UNAVAILABLE`，不会在不可变 runtime 内恢复在线安装面。spaCy 与模型必须作为后续受审离线
物料进入 prefix/rootfs 契约；rootfs builder 不临时塞回 packaging tool，也不把当前未携带相关物料解释为
NER 已验收。
