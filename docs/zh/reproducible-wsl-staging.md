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

1. `source_root`：无 symlink 的绝对来源根；必须先按调用方传入的词法路径检查绝对性并遍历 `lstat` 拒绝
   symlink 链，再允许 `resolve`，不能让解析结果掩盖相对路径或链接输入；base tar、provenance JSON 和
   notice 文件均位于其中；
2. `base_rootfs`：干净、固定版本和 SHA-256 的 tar 或 gzip tar，不接受在线下载或隐式容器 tag；
3. `runtime_prefix`：独立的 #46 prefix，完整验证后才允许 overlay；
4. `provenance`：逐输入文件来源与许可证、技术组件、notice 和额外泄漏哨兵；
5. `artifact_version`、`architecture` 与 `source_date_epoch`；
6. 不存在或为空的绝对 `target` 目录。

### 2.1 受控 base 的形成

`base_rootfs` 不得由 `docker export`、宿主 `/`、运行中容器或在线 `apt install` 的隐式结果直接充当。
首版 x86_64 base 固定从 Ubuntu 24.04 OCI manifest digest 出发，并把以下内容作为独立、可哈希的构建输入：

- OCI index/manifest、config 和全部 layer blob；平台必须精确为 `linux/amd64`；
- 完整本地 `.deb` 闭包及每个包的文件名、版本、architecture、SHA-256；
- 生成该闭包时使用的 Release/InRelease、Packages 索引或等价 snapshot 身份；
- 每个二进制包随附的 copyright/notice；
- 固定 `source_date_epoch` 和 base recipe 版本。

联网解析和下载只能发生在“准备锁定输入”阶段。形成 `.deb` bundle 后，两个 base 构建都必须在
`--network none` 下只消费同一 bundle；不得在第二次构建重新解析仓库。base 至少携带与 runtime 同源的
CPython 3.12、venv/headers、所需 native runtime、`gcc`/binutils（Triton 首次编译需要）、LibreOffice、
受控 fonts 和 pandoc。GPU display/compute driver 不进入 rootfs，由 WSL/容器运行平台注入。

OCI layer 必须按 whiteout 语义安全物化，随后先完成输入审计，再按固定规则移除容器运行时伪文件与
`/etc/resolv.conf`、`/etc/hosts`、`/etc/hostname`、`.dockerenv`、apt cache/list/log。最终 base tar 使用
排序路径、numeric owner、固定 mode/mtime；不得把容器创建时间带入 tar。base lock 必须把 package→file
集合、包树摘要与 notice 绑定，不能只在 provenance 中自报 source/version/license。

materializer 只在 target 同目录的私有 `.tmp-*` 目录中写入 base tar、notice、build lock 与 provenance，
全部完成后才原子发布。从创建私有目录开始，任何离开构建体的路径——包括 `KeyboardInterrupt`、
`SystemExit` 等 `BaseException`——都统一进入覆盖 acquisition 与 body 的 outer `finally`，尽力删除本轮目录并
原样保留中断，不能让部分多 GB base tar 变成下一轮构建不可见的长期残留。cleanup 自身被再次异步中断属于
不可消除的确认边界，不以盲目重试承担路径复用误删风险。若清理本身再失败，
原始控制流 `BaseException` 保持不变，并在异常自身允许时尽力附固定无路径 note；普通失败则以稳定
`ControlledBaseError` 显式上报二次清理失败，并保留 cleanup 与 primary cause 链。package lock 与 materializer
scratch 使用先确定 UUID 路径、再进入显式清理边界的生命周期，不依赖可在 `__exit__` 中改写原异常的隐式清理。
递归删除抛出 `FileNotFoundError` 时，只有重新检查确认顶层私有目录已经不存在，才能视为幂等清理成功；子项被
并发删除但顶层仍存在时必须按清理失败处理，不能继续发布或静默遗留物化树。
发布前得到的 base SHA-256、计数与返回结果均在提交前组装；成功发布后不得重读大文件或再对已消失的外层临时名执行
`rmtree`，避免显式 post-commit 工作制造“产物已提交、调用方却收到失败”的歧义状态。

固定 Ubuntu 24.04 base 还预置了 `ubuntu` 用户/同名组（UID/GID 1000）、多个附加组成员、shadow/gshadow
身份以及 subuid/subgid 范围；而 fixed overlay 必须把 1000 留给 `docrestore`。materializer 必须在完整校验
上游 dpkg payload 后、生成最终 owner/provenance 前，按以下固定账户清理规则改写 base，rootfs builder 的
UID/GID 冲突门不得因此放宽：

- `/etc/passwd`、`/etc/group`、`/etc/shadow` 必须是直接 regular UTF-8/LF 文本；已有
  `/etc/gshadow`、`/etc/subuid`、`/etc/subgid` 采用同一要求。所有行严格校验字段数、身份名、十进制
  UID/GID/range 与成员列表，目标身份、目标范围或同一成员重复、交叉文件缺失/不一致均 fail-closed；
- 只允许清理名称精确为 `ubuntu` 且 passwd/group 身份精确为 UID/GID 1000 的预置身份；任一其他用户或组
  占用 1000 必须失败，不能顺带删除；
- 删除 ubuntu 的 passwd/group/shadow/gshadow/subuid/subgid 身份行，并从 group 的成员字段及 gshadow 的
  admin/member 字段精确移除 `ubuntu`；非目标行保持原字节，目标成员行除对应列表字段外保持不变；
- 改写后再次解析全部账户文件，确认名称 `ubuntu`、UID/GID 1000、附加组成员和 subordinate ID 身份均无
  残留。最终改写字节必须进入逐文件 provenance SHA-256、base tar SHA-256 和 build lock；若路径属于
  dpkg `.list`，还必须进入对应 `installed_tree_sha256`，否则保留 `oci-base` owner 并由 OCI layer 身份与
  最终逐文件 hash 共同绑定。不得把上游 md5 校验前的字节冒充最终内容。

同一固定 Ubuntu 输入中的 `libllvm20:amd64=1:20.1.2-0ubuntu1~24.04.3` 在
`/usr/lib/x86_64-linux-gnu/libLLVM.so.20.1` 携带陈旧的 `DT_RUNPATH=$ORIGIN/../lib`；按 guest 词法语义
它解析为不存在的 `/usr/lib/lib`。不得创建该伪目录，也不得放宽最终 ELF 结构/RPATH 门。materializer
只允许在
上游 deb SHA-256、dpkg status/`.list`/md5sums、最终 owner 和原始文件 SHA-256 全部完成校验后，对这个
唯一固定 package/version/architecture/path/owner/deb/file 身份执行一次纯字节原位收缩：先确认
`DT_RPATH` 为空且 `DT_RUNPATH` 恰好只有 `$ORIGIN/../lib`，再删除对应 dynamic tag 并把旧 dynstr 完整
覆写为 NUL，随后重新解析并确认两类 search path 均为空。package 缺失时不合成该输入；只要 package 或
目标路径出现而任一身份、动态表结构、search item 或编辑前后字节约束漂移，就必须 fail-closed。改写后的
文件 SHA-256 必须参与最终 owner 文件记录、`libllvm20` 的 `installed_tree_sha256`、base tar、provenance
与后续技术 SBOM 重算；原始 deb SHA-256 继续作为不可变上游来源身份保留。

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

真实构建只接受 schema v2；v1 已从所有 build 入口移除，只用于解释历史设计，不存在 fixture bypass。
`base_build` 扩展绑定规范 base、OCI 和包闭包：

```json
{
  "schema_version": 2,
  "base_build": {
    "recipe_version": "ubuntu-oci-deb-v1",
    "base_rootfs_sha256": "64-lowercase-hex",
    "oci_manifest_digest": "sha256:...",
    "oci_config_digest": "sha256:...",
    "oci_layer_digests": ["sha256:..."],
    "oci_layer_diff_ids": ["sha256:..."],
    "removed_paths": ["etc/resolv.conf"],
    "cleanup_policy": "ubuntu-oci-deb-cleanup-v1",
    "package_lock_sha256": "64-lowercase-hex",
    "capabilities": [
      "binutils",
      "fonts",
      "gcc",
      "libreoffice-impress",
      "libreoffice-writer",
      "pandoc",
      "python3.12",
      "python3.12-headers",
      "python3.12-venv"
    ],
    "packages": [
      {
        "name": "python3.12-minimal",
        "version": "3.12.3-...",
        "architecture": "amd64",
        "source_kind": "deb",
        "deb_sha256": "64-lowercase-hex",
        "installed_tree_sha256": "64-lowercase-hex",
        "notice_target": "python3.12-minimal.copyright"
      }
    ]
  }
}
```

`packages` 必须按 `(name, architecture)` 排序且唯一，architecture 允许目标架构或 `all`。来自显式
`.deb` 的包使用 `source_kind=deb` 并必须携带 `deb_sha256`；从固定上游 OCI layer 继承的包使用
`source_kind=oci-layer` 且 `deb_sha256=null`，其来源由 layer digest/diffID 绑定。每个已安装 dpkg 普通
文件/链接必须由恰好一个包或显式 generated-base 规则拥有；`installed_tree_sha256` 对最终安装投影按
`path + NUL + kind + NUL + sha256 + LF` 排序累加计算。`files` 中的 base 条目还必须携带同一 `kind` 与
`owner`（例如 `dpkg:python3.12-minimal:amd64`）。notice target 必须存在于同一 provenance 的 `notices`，
SHA 与 package copyright 字节一致。`base_rootfs_sha256`、全部 layer/diffID、package lock、实际清理路径
和九项 capability 证据共同进入受信 hash 集。技术 SBOM 可以继续标记
`technical-skeleton` 和 `c0-approved=false`，但不能伪造已经完成法律许可判定。

### 3.1 Base 与 runtime prefix provenance 合并

受控 base materializer 输出的 schema v2 fragment 是合并器的只读输入；合并器必须先用最终
`RootfsProvenance` schema 复核它，并逐字段原样保留 `base_build`、base 文件、组件、notice 和泄漏哨兵。
fragment 同目录的固定 base tar 与每份 notice 还要重新核对普通文件类型和 SHA-256，不能只信 JSON 自报。

runtime prefix 必须先通过 rootfs builder 使用的完整 #46 Paddle release verifier，再进行逐文件归属：三个
venv 的 `site-packages` 文件只能由唯一顶层 `.dist-info/RECORD` 拥有，除 RECORD 自身外每条记录必须同时
提供且匹配 hash/size；distribution 名称、版本和许可证只取同一 owner 的 `METADATA`，缺失、占位或无法
唯一解释时失败。六个模型按已验证 profile 的固定 id/revision 归属，许可证只接受已纳入模型 tree digest
与 manifest allowlist 的 `README.md` front matter 声明。其余 entrypoint、worker、frontend、config 和
生成元数据按 manifest role 与 build/version 映射；venv 解释器骨架单独映射到已验证的 CPython base
身份。manifest 自身也必须作为普通文件加入，最终 `runtime-prefix` 记录必须与 prefix 全部非目录 member
精确相等。

合并结果仍只是 `internal-only`、`c0-approved=false` 的技术 provenance/SBOM 输入，不替代 #47 的正式
许可证兼容性、notice 义务或再分发审查。合并器不得用 `unknown`、`NOASSERTION` 或按角色生成的宽泛
第三方许可证占位值越过缺口。

package lock 与 combined provenance 共用 Linux no-replace 文件发布原语：在 target 同目录创建私有临时
普通文件，完成写入、mode/mtime 设置与 `fsync` 后，通过
`renameat2(RENAME_NOREPLACE)` 一次性移动到 target。成功时临时名称同时消失，不再存在“target 已发布、
随后临时 hardlink 清理失败”的尾部状态；target 已存在时必须保留既有 inode 和字节并失败，不能用
`os.replace()` 覆盖耗时构建期间出现的并发产物。运行平台缺少该 Linux 原语时失败关闭，不退回
`exists + rename`、`lstat + unlink` 或其他带 TOCTOU 的组合。两条路径的 payload 摘要、计数与结果对象都在
rename 前闭合，成功后只返回已组装结果。发布前普通失败与临时文件清理再失败时，清理失败显式上报并保留
原失败为 cause。发布文件用底层 descriptor 完整写入并显式 close，不使用会在 `__exit__` 中改写 body 异常的
文件上下文；创建前先记录不可猜的 UUID 临时名，因此 open 已创建但 FD 尚未登记的中断仍可删除目录项。close 前先从
可重试资源表移交 descriptor owner，抛错后按终态未知处理，绝不依据 fd number/inode 重试，以免误关并发复用的
FD。极窄异步中断可能令已 unlink 的 inode/FD 只能由进程退出回收，这是避免扩大为并发
误关或线程 signal mask 污染的保守边界。多项清理同时失败时，控制流 `BaseException` 优先，其次才是会留下目录项的 unlink 失败。原始控制流对象
始终保留，note 只做 best-effort 运维补充。rename 前同样先移交临时路径 owner，只有 syscall 明确返回失败才
重新接管并清理；控制流中断使发布终态未知时允许留下可识别 `.tmp-*`，不能按可能已被复用的路径猜测删除。
这些约束消除了已知的显式提交后
cleanup/readback，但不把 syscall 已提交与进程被异步强杀之间不可消除的确认歧义冒充为跨进程事务。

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

最终 member 复核必须与 prefix 输入门使用同一条精确例外：仅当 regular file 位于当前
`artifact_version` 对应的
`/opt/docrestore/releases/<artifact_version>/runtime/paddle-server/lib/python3.12/site-packages/numpy/_core/tests/_natype.py`
时，允许该 NumPy import 必需源码穿过通用 `tests` 排除规则。例外不得按后缀、父目录或任意 release
版本匹配；release 根之外、其他版本、`paddle-client`、同目录邻近测试文件，以及把该叶子伪装成
directory 的输入仍必须失败。构建器可保留通往这个唯一 regular file 的合成目录祖先，但这些祖先不构成
可导入任意 `tests` 内容的目录级豁免。

同理，LiteLLM 静态 UI 的精确 control 路径
`/opt/docrestore/releases/<artifact_version>/runtime/control/lib/python3.12/site-packages/litellm/proxy/_experimental/out/chat/credentials`
只允许作为当前 release 中非空、且全部由直接、非禁止 regular children 使用的 directory；其他 release、
`paddle-client`、同名 regular file、空目录、嵌套子目录或邻近 credential 路径仍受通用发行排除规则拒绝。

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

### 5.1 #46 release 的完整复核

rootfs builder 不能把“通用 manifest hash 正确”解释为完整 #46 通过。overlay 前必须复用生产 verifier，
同时证明：

- manifest 只声明唯一 required Paddle aggregate profile；
- client/server 两套 venv 的 `pyvenv.cfg`、复制解释器和 base identity 与 control 使用同一系统 Python；
- profile digest、固定 profile id/revision、六模型固定 revision/content/tree digest、八个 slot、server config、
  worker/bootstrap 路径全部通过共享校验；
- runtime prefix 的路径排除规则与 #46 staging allowlist 一致。运行时确需的 NumPy `_natype.py` 只能使用
  精确路径例外；Ray dashboard/source map、模型 `.gitattributes`、包内 `pyproject.toml`、AGENTS/CLAUDE/
  `.gitignore` 必须在 staging 中按唯一 RECORD owner/hash/size 裁剪，不能在 rootfs 复制时静默删除，也不能
  放宽整个 `tests`/`build` 目录。
- PyCryptodome 的 `Crypto/SelfTest/**` 是发行开发测试物，只允许在 Paddle client/server staging 按精确树
  裁剪；整树每个普通文件都必须由直接 `pycryptodome-*.dist-info/RECORD` 唯一归属且 hash/size
  完全匹配，任一 symlink、特殊文件、未登记文件、多 owner 或非 PyCryptodome owner 都必须在改写
  RECORD 前失败。删除顺序固定为“闭合物理树与 owner 声明 → 原子同步 RECORD → 删除整树 →
  重新读取 RECORD 并复核路径已完全消失”；control 和其他角色不得借此规则扩大裁剪面。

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

### 6.1 全量 native 结构门与最终上限

builder 必须扫描 prefix 和 base 中的全部 ELF：

- 校验 ELF class、endianness、machine、`PT_INTERP`、`DT_NEEDED` 字符串结构和 RPATH/RUNPATH；
- `PT_INTERP` 必须解析到 guest 内同架构 ELF；每条 RPATH/RUNPATH 必须按 guest root 与 `$ORIGIN` 词法
  解析到真实 guest directory，不得借用构建 cwd、宿主 `LD_LIBRARY_PATH` 或宿主文件；
- 仅允许显式 external-driver allowlist 中的 WSL 注入对象（例如 `libcuda.so.1`），不得把宿主 NVIDIA driver
  复制进 artifact；
- malformed ELF、越界或不存在的 RPATH/RUNPATH、错误 machine、非法 interpreter 或打包 external driver
  均失败。

该全量结构门不对每个第三方 ELF 的每条 `DT_NEEDED` 做通用静态闭合。Paddle/torch/vLLM wheel 会携带
Python 预加载对象和仅由可选 backend 使用的 native 对象，未使用对象不要求逐个可独立 `dlopen`；它们由
final clean-rootfs 的 production import、GPU 和 Office 动态验收覆盖。control Python 仍由
`_verify_python_base_contract` 按冻结契约精确闭合 interpreter 和 direct `DT_NEEDED` 的 terminal
path/hash/size/mode，不得用这条边界放宽控制面。

member/展开字节上限按最终 rootfs 统一计费，包含 base、完整 prefix、notice 与 generated overlay；不得只对
base 计费或把被 overlay 覆盖的输入排除在前置检查之外。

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
符号、package manager/build cache、离线安装包、凭据和私钥路径。内容门禁按完整 PEM private-key block
语义扫描：只在受支持且相同的 `BEGIN`/`END` label 之间存在非空、合法 Base64 body 时命中，必须跨流式
读取边界保持状态；支持 `PRIVATE KEY`、`RSA PRIVATE KEY`、`EC PRIVATE KEY`、
`OPENSSH PRIVATE KEY` 及兼容的 encrypted/DSA private-key label，二进制中的孤立 header 不得误报。
provenance 提供的 leak marker 和构建绝对路径仍按原始字节精确匹配。内联 source map 按指令名与
`data:` 大小写无关、`=` 两侧 ASCII 空白等价的语义识别，普通外部 `.map` 引用不应误报。命中时只报告
稳定原因，不回显 secret。路径判断须检查全部复合 suffix：任一独立 `.map` 段都属于 source map，即
`.js.map.gz`、`.css.map.br` 和大小写变体即使外层还有压缩扩展名也必须拒绝。
rootfs builder 自身随 DocRestore wheel 安装进入 runtime prefix，同样属于被扫描内容；默认签名不得以连续
字节出现在任何会被 wheel 打包的源码中，也不得为规避自命中而跳过 builder 或其他单个文件。无 GPU 门禁
必须覆盖实际安装后的 DocRestore package tree，证明完整 prefix 扫描不会被扫描器自己的规则阻断。

受控 Ubuntu base 只允许一个整文件身份绑定的语义 PEM 扫描例外：
`usr/lib/x86_64-linux-gnu/libgnutls.so.30.37.1` 内置的 GnuTLS FIPS/KAT 公开私钥向量。该例外必须同时固定
文件 SHA-256 `ddbae2995750875c07bc218d12a062d73f8250678f54dedda7e9be5068781c98`、provenance
`owner=dpkg:libgnutls30t64:amd64`、`source=ubuntu:libgnutls30t64`、版本
`3.8.3-1.1ubuntu3.6`，以及同名 amd64 `.deb` package 的版本、`source_kind=deb`、输入 SHA-256
`b8944756260c5ea6b7fac019745f931f905aa7a4df0763676b1b25c911b692e2`、installed-tree SHA-256
`618a8e7d9d9a1eb36be4b2360983437f4134dbf456c1601212ad6a20a864291b`、同一输入 SHA 的 SBOM
component 和 package-lock SHA-256
`9c7704d334a4cf3536cf63bdd47ccf470648ae02b10323e7f2822fb371c17384`。只有全部身份在读取前精确一致，且
读取后重新计算的整文件 SHA 仍精确一致时，才可对这一文件关闭语义 PEM block 检查；显式 leak marker 与
内联 source-map 扫描仍必须执行。任一字节、路径、kind、owner、source、版本、package、`.deb` 输入、
installed tree、component 或 package lock 漂移均 fail-closed。不得按 ELF 类型、包名或目录泛化跳过，也
不得修改、裁剪或重写 base 文件来消除上游 KAT 向量。

构建结束后重新读取 `.wsl` 并验证：member 集与 inventory 一致、配置/marker 字节正确、没有
`/etc/resolv.conf`、kernel/initramfs、危险类型或链接逃逸。只有这一复核通过才原子完成 target。调用方
预先创建的空 target 目录应由 Linux `rename`/`os.replace` 直接原子替换；不得先 `rmdir` 再发布，否则
替换失败会删除调用方目录并产生可见空窗。

此门禁不替代[商业发行边界](commercial-boundary.md) §7–§8：当前依赖/模型许可证、正式 EULA、完整
SBOM、签名和真实安装包复核仍未完成，`C0` 保持关闭。CLI 不提供 publish、push、sign、install、import
或 unregister 子命令。

## 9. Linux 验收与明确遗留

每次无 GPU 构建至少执行：

- 恶意 tar 的 traversal、device/FIFO、hardlink/symlink escape 和 archive bomb 失败用例；
- hardlink 物化后的逐路径逻辑展开量超过上限时失败，即使 tar 中唯一 regular payload 本身没有超限；
- 缺 root、密码 hash、`resolv.conf`、kernel/initramfs、provenance 缺口和泄漏 sentinel 失败用例；
- 真实二进制 shape 中的孤立 private-key header 通过，完整 PEM private-key block 即使跨读取边界也失败；
- 内联 source map 的大小写、空白及跨流式读取边界变体失败，普通外部 source map 引用通过；
- `/usr/bin/python3.12`、`/usr/bin/python3` symlink、stdlib 投影、ELF identity 或 architecture/machine
  任一不匹配的失败用例；
- prefix 篡改、任意 overlay、非空 target 和 symlink 输入 fail-closed；
- 实际安装后的 DocRestore package tree 全文件泄漏扫描通过，且不为 builder 源码设置扫描例外；
- 两个不同绝对 `source_root`、prefix 与 target 的独立构建逐文件 hash 完全一致；
- `.wsl` 重开验证固定配置、用户、权限、marker、inventory、SBOM 和 notices。

Linux 完成门必须直接导入生成的 `.wsl`，在无源码 checkout、无宿主 prefix/Python/stdlib/headers/system
library/pandoc bind 的环境运行。容器须断网、rootfs 只读、产品进程 UID/GID 1000，只给契约中的数据、
cache、log、run、tmp 和 home 可写；GPU driver 只由运行平台注入。验收依次覆盖：

1. `runtime-host --verify-install --json`；
2. readiness 的 profile id/revision/digest 精确一致；
3. malformed 任务隔离后仍 ready；
4. document-VL → Markdown + DOCX、code-basic → files/ZIP、PPT-VL → Markdown + PPTX，并观察合法切换期
   `503 starting → 200 ready`；
5. 子进程环境、日志/content sentinel、GPU active；
6. SIGTERM exit 0，端口、进程、GPU、registry 与 lease 全部收口；
7. `docker inspect/diff` 或等价证据证明没有宿主系统依赖挂载，且只写声明目录；artifact/prefix 运行前后
   摘要不变。

两套 base、prefix、source root 和 target 必须来自不同绝对路径但共享同一锁定输入；`.wsl`、inventory、
SBOM、notices-input、notices tree 和 internal-only marker 逐字节一致。本模块的 fixture 与历史 #46 prefix
容器 smoke 都不能替代该证据。

Windows `.wsl` 安装/导入、localhost/GPU、启动、保留数据/完整删除卸载和 Windows 生命周期证据属于
W3/W5；在 Windows 设备就绪前保持明确未验，不用 Linux 容器结果冒充。正式 EULA、完整许可批准、签名和
`C0` tag 继续属于 #47；#48 的 Linux technical artifact 仍必须标记 internal-only。

#46 的 `runtime/control` 仍由 `venv --copies` 生成，但已通过 `rootfs-system-v1` 把外部 base 依赖变成冻结
契约。rootfs builder 在 overlay 前严格加载 `runtime-dependencies.json`，核对 prefix 内 control executable
与四字段 `pyvenv.cfg`，再直接在未解包的 base member 图上交叉验证固定 `/usr/bin/python3.12`、
`/usr/bin/python3 -> python3.12`、Python metadata 与 artifact architecture、stdlib 规范投影，以及 ELF
interpreter/`DT_NEEDED` 的 terminal path/hash/size/mode。仅通过 prefix manifest 或只存在同名系统文件均
不能放行。

旧版 v1 契约只闭合控制面 Python。真实 #48 构建必须按本文补充契约同时冻结 Paddle-only 两套解释器、
模型和 Office/pandoc，并通过 clean-rootfs 动态验收 production import、GPU 与 Office 链路；DeepSeek 不进入
首版 artifact，GPU driver 仍由部署层管理。

#46 的收口 prefix 明确删除 `pip`/`setuptools`；production API 已把 `POST /api/v1/ner/setup` 固定为
`NER_SETUP_UNAVAILABLE`，不会在不可变 runtime 内恢复在线安装面。spaCy 与模型必须作为后续受审离线
物料进入 prefix/rootfs 契约；rootfs builder 不临时塞回 packaging tool，也不把当前未携带相关物料解释为
NER 已验收。
