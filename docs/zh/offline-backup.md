<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# 私有仓离线备份与无 GitHub Actions 同步

> 状态：issue #50 的操作契约。本文只覆盖本人受控设备之间的内部备份与恢复，不授权把 Pro 历史、
> benchmark 原始证据或模型上传到公开 remote、公开 registry、第三方网盘或交付给客户。

## 1. 目标与边界

即使 GitHub-hosted Actions 临时不可用，源码备份、设备间同步和本地质量门禁也不能形成单点阻塞。备份同时要
满足：

- Git 全部 refs 可恢复，恢复后的 HEAD、refs、commit 数量和对象完整性与源仓一致；
- 已提交的结构化 benchmark snapshot 与 ignored 原始证据都有可校验副本；
- bundle、OCR 原始输出和模型均按私有商业材料处理，密钥与密文分开放置；
- 备份与恢复不依赖 GitHub Actions，本地门禁结果也不冒充独立远端 CI。

`git bundle --all` 只包含已提交 Git 对象和 refs，**不包含**工作区未提交修改、untracked/ignored 文件、
GitHub Issue/PR 元数据、模型缓存或 Conda 环境。工作区非干净时只能显式使用 `--allow-dirty`，且清单会
记录这一事实；这类 bundle 不得表述为“覆盖当前工作树”。

## 2. 备份物料

| 物料 | 内容 | 保存与访问边界 |
|---|---|---|
| `source.bundle.enc` | `git bundle --all` 的全部本地 refs，经验证后加密 | 本人受控的仓库外第二存储位置；不得提交进任何仓库 |
| `manifest.json` / `verification.json` | HEAD、refs/commit 数量与摘要、密文哈希、恢复演练结果 | 保持明文便于审计，但分别由 `manifest.auth.json` / `verification.auth.json` 以独立 PBKDF2-HMAC-SHA256 sidecar 认证；不记录源仓、备份根或密钥的绝对路径 |
| `structured-snapshots/` | `HEAD` 已提交的 `benchmarks/w0/` 脱敏结构化 snapshot | 从 Git blob 导出而非读取工作树，同 bundle 保存，并逐文件校验 SHA-256 与 blob identity |
| `benchmark-evidence.tar.gz.enc` | ignored 的 `output/bench/` 原始证据及 snapshot 引用、但未受 Git 跟踪的输入 | OpenSSL AES-256-CBC + PBKDF2 加密并以独立 HMAC-SHA256 验完整性；恢复口令不与密文同盘 |

模型不进入上述通用工具：优先按 snapshot 记录的 revision/tree hash 重新获取。确需离线保存时，只
allowlist 精确模型 payload，单独加密、单独记录 tree hash，并限定在本人受控设备内部恢复；这不等于
已经取得商业再分发权，也不能把整个用户缓存或 Conda 环境打包。

## 3. 创建与验证

### 3.1 前置条件

1. 第二存储位置必须在仓库外，且不能位于将来卸载或清理的产品数据根内；优先使用加密移动介质或本人
   控制的局域网存储。`--destination` 与 `--restore-root` 必须是两个互不包含的目录，二者也都不能包含
   源仓；避免临时明文进入备份介质、或清理临时恢复目录时触碰备份和源码。
2. 口令文件必须是普通文件、不是符号链接，权限不得开放给 group/other，并与密文放在不同存储位置。
   推荐由密码管理器生成；也可在受控位置生成一次随机口令：

   ```bash
   openssl rand -hex -out <private-key-dir>/docrestore-backup.passphrase 32
   chmod 600 <private-key-dir>/docrestore-backup.passphrase
   ```

3. 先运行本地等价门禁并单独记录终态：

   ```bash
   PYTHONPATH="$PWD/backend" bash scripts/check_quality.sh
   bash scripts/check_diagrams.sh
   pre-commit run --all-files
   ```

4. 工具依赖系统 `git` 与支持 `enc -aes-256-cbc -pbkdf2` 的 `openssl` CLI；运行前用
   `git --version`、`openssl version` 确认当前受控主机/WSL 已提供。OpenSSL 只是本人的离线备份运维
   前置条件，没有加入 Python 产品运行依赖，也不因本工具存在而获准随安装包分发；若未来内嵌或随包
   交付，必须锁定实际版本并纳入 SBOM、notice 与许可复核。
5. 创建前确认所有 evidence allowlist 已停止写入，尤其是 benchmark GPU sampler 和 OCR 输出进程。
   若创建后的流式解密复验报告文件数、总字节数或 tree hash 不一致，必须先定位仍持有证据文件的写者，
   按其正常生命周期契约停止并确认树稳定后重建；不得保留 partial、排除变化文件或放宽摘要来换取成功。

备份不应因代码门禁失败而被阻止，但失败的快照必须标记为不可用于 benchmark/发行验收。三条命令必须
串行执行，避免多个 pre-commit 进程同时操作工作区。

### 3.2 一键创建

```bash
python3 scripts/offline_backup.py create \
  --destination <controlled-backup-root> \
  --restore-root <temporary-restore-root> \
  --passphrase-file <private-key-file> \
  --extra-evidence-path <snapshot-referenced-ignored-input>
```

若工作区确有已知且另行保护的未提交修改，追加 `--allow-dirty`。工具按以下顺序 fail-loud：

1. 校验目标位于仓库外、口令文件权限安全；
2. 对源仓运行 `git fsck --full`，创建并验证 `git bundle --all`；记录并在恢复仓重建除 `HEAD` 外的
   symbolic refs，避免 bundle/fetch 把 symbolic ref 静默展平为 direct ref；
3. 从已记录的 `HEAD` Git blob 导出并校验 W0 snapshot；即使使用 `--allow-dirty`，也不会把 staged、
   unstaged、intent-to-add、稀疏工作树内容或经父目录 symlink 指向的仓外内容复制到明文 snapshot；
4. 将 `output/bench/` 直接流式写入 OpenSSL，不在中间目录落明文 tar；
5. 在独立临时 bare 仓恢复全部 refs，复核 HEAD、refs 摘要、commit 数量并再次运行 `git fsck --full`；
6. 流式解密 benchmark 包并重算文件树摘要，不把 OCR 原始内容解压到磁盘；
7. 先认证 `manifest.json`，再使用其中任何路径或审计字段；仅在全部检查通过后写出带独立 HMAC sidecar
   的 `verification.json`。后续复验会先认证已有 verification，篡改“工作树干净”“远端 CI 已通过”或
   snapshot 哈希等明文审计元数据都会 fail-loud。

### 3.3 独立复验

密文复制到第二介质或另一台本人受控设备后，重新运行：

```bash
python3 scripts/offline_backup.py verify \
  --backup-dir <backup-run-directory> \
  --restore-root <temporary-restore-root> \
  --passphrase-file <private-key-file>
```

独立复验会把 bundle 解密到权限为 `0600` 的临时文件，验证后立即清理。需要建普通工作树时，在受控
临时目录解密并执行：

```bash
openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -md sha512 \
  -pass file:<private-key-file> \
  -in <backup-run-directory>/source.bundle.enc \
  -out <temporary-source.bundle>
git clone --branch dev <temporary-source.bundle> <restored-worktree>
git -C <restored-worktree> fsck --full
```

恢复库默认 remote 只能指向本地 bundle/恢复仓。需要重新连接私有 GitHub remote 时，先人工核对 URL；
禁止把 Pro 历史指向公开 `DocRestore` remote。

认证可以发现单个文件篡改、组件替换和不同备份之间的混装；攻击者若整体回放一套过去确实有效的备份
及其认证 sidecar，单靠该备份自身无法判断它是否“最新”。需要防回滚时，应在另一受控位置保存预期的
run name / manifest SHA-256，或由后续签名目录提供外部可信锚点。

## 4. 无 Actions 阶段的 Git 同步

当前 workflow 只在以下情况自动触发：

- push 到 `main` 或 `dev`；
- 创建或更新任意 pull request。

因此首选完全离线传输 bundle。确需经私有 GitHub 临时同步时，只 push 到不叫 `main`/`dev` 的私有临时
分支，且不创建 PR；不得把 bundle、benchmark 原始证据、模型或口令作为 Git 文件提交。无需为省额度修改
workflow；恢复 GitHub CI 后仍按原 workflow 跑完整门禁。

## 5. Windows/WSL 后续验收

Windows 设备就绪后，将已验证密文经受控介质或本人局域网传输，在 Windows/WSL 侧再次执行独立复验，
并核对：

- `dev` 与所需 refs 的 SHA 和源仓一致；
- 私有历史没有进入公开 remote；
- benchmark snapshot、原始证据及必要输入的哈希一致；
- 本地门禁通过，但仍明确标记“远端 CI 未验收”。

该条件项不降低 WSL 同机 benchmark 或商业发行 `C0` 的验收标准。
