#!/usr/bin/env bash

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

# DocRestore 中国大陆网络一键环境配置脚本
#
# 解决大陆网络下 conda（repo.anaconda.com 超时）与 pip（pypi.org 慢）拉不动依赖的问题。
# 做法：进程内注入国内镜像源，零全局污染——不写用户 ~/.condarc / pip.conf：
#   - conda：生成临时 condarc（CONDARC 环境变量指向它），default_channels 重定向到
#     清华/USTC 镜像（同时绕开 defaults 的 anaconda ToS 与 repo.anaconda.com）。
#   - pip：export PIP_INDEX_URL=<国内 PyPI>，子进程 pip（含 paddleocr 内部调用）继承。
#   - HuggingFace：export HF_ENDPOINT=https://hf-mirror.com（VL server 模型走 HF 时加速）。
# 随后复用现有 setup_backend.sh / setup_paddle_ocr.sh，环境变量继承生效。
#
# 用法：
#   ./scripts/setup_cn.sh                     # 后端 + PaddleOCR(client+server)，paddle 自动探测
#   ./scripts/setup_cn.sh --backend-only      # 仅后端 docrestore
#   ./scripts/setup_cn.sh --no-server         # 后端 + client（不装 GPU VL server）
#   ./scripts/setup_cn.sh --paddle=cpu        # client 强制装 CPU 版 paddle（低硬件）
#   ./scripts/setup_cn.sh --mirror=ustc       # 用中科大镜像（默认清华 tuna）
#   ./scripts/setup_cn.sh --help
#
# 环境变量（等价于同名参数，参数优先）：
#   CN_MIRROR        镜像源：tuna（默认）| ustc
#   PADDLE_VARIANT   client paddle 变体：auto（默认，探测）| cpu | gpu

set -euo pipefail

# ──────────── 定位项目根目录 ────────────

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

# ──────────── 默认值 ────────────

CN_MIRROR="${CN_MIRROR:-tuna}"          # tuna | ustc
PADDLE_VARIANT="${PADDLE_VARIANT:-auto}" # auto | cpu | gpu（透传给 setup_paddle_ocr.sh）

INSTALL_BACKEND=true
INSTALL_CLIENT=true
INSTALL_SERVER=true      # 全链路默认含 server；无 GPU 时自动跳过（除非 --force-server）
FORCE_SERVER=false       # 无 GPU 也强装 server（flash-attn 源码编译，通常会失败）
INSTALL_FRONTEND=false   # 前端可选（Node/npm）；--with-frontend 开启
NPM_REGISTRY="${NPM_REGISTRY:-https://registry.npmmirror.com}"  # 大陆 npm 镜像

# ──────────── 颜色输出 ────────────

RED='\033[0;31m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
YELLOW='\033[1;33m'
NC='\033[0m'

log()  { echo -e "${GREEN}[cn-setup]${NC} $*"; }
warn() { echo -e "${YELLOW}[warn]${NC} $*"; }
err()  { echo -e "${RED}[error]${NC} $*" >&2; }

# ──────────── 参数解析 ────────────

show_help() {
    echo "用法: $0 [选项]"
    echo ""
    echo "中国大陆网络下用国内镜像一键安装 DocRestore conda 环境（零全局污染）。"
    echo ""
    echo "选项："
    echo "  --backend-only     仅安装后端 docrestore 环境"
    echo "  --client-only      仅安装 PaddleOCR client 环境（ppocr_client）"
    echo "  --no-server        安装后端 + client，不装 GPU VL server（ppocr_vlm）"
    echo "  --force-server     无 GPU 也强装 server（默认无 GPU 跳过）"
    echo "  --with-frontend    额外装 Node.js/npm + 前端依赖（用于 start.sh all）"
    echo "  --paddle=cpu|gpu|auto  client 的 paddle 变体（默认 auto 探测）"
    echo "  --mirror=tuna|ustc     镜像源（默认 tuna 清华）"
    echo "  --help             显示帮助"
    echo ""
    echo "镜像覆盖：conda(临时 condarc) + pip(PIP_INDEX_URL) + HuggingFace(HF_ENDPOINT)"
    echo "均为进程内生效，不修改 ~/.condarc 与 pip.conf。"
}

for arg in "$@"; do
    case "$arg" in
        --backend-only)
            INSTALL_CLIENT=false
            INSTALL_SERVER=false
            ;;
        --client-only)
            INSTALL_BACKEND=false
            INSTALL_SERVER=false
            ;;
        --no-server)
            INSTALL_SERVER=false
            ;;
        --force-server)
            FORCE_SERVER=true
            ;;
        --with-frontend)
            INSTALL_FRONTEND=true
            ;;
        --paddle=*)
            PADDLE_VARIANT="${arg#*=}"
            ;;
        --mirror=*)
            CN_MIRROR="${arg#*=}"
            ;;
        --help|-h)
            show_help
            exit 0
            ;;
        *)
            err "未知参数: $arg"
            show_help
            exit 1
            ;;
    esac
done

# 参数合法性校验（fail-fast，不静默纠正）
case "$PADDLE_VARIANT" in
    auto|cpu|gpu) ;;
    *) err "--paddle 取值非法: $PADDLE_VARIANT（应为 auto|cpu|gpu）"; exit 1 ;;
esac
case "$CN_MIRROR" in
    tuna|ustc) ;;
    *) err "--mirror 取值非法: $CN_MIRROR（应为 tuna|ustc）"; exit 1 ;;
esac

# ──────────── 镜像源解析 ────────────
# 清华与 USTC 的 anaconda 镜像同构（/anaconda/pkgs/main、/anaconda/cloud/<channel>）。

resolve_mirror() {
    case "$CN_MIRROR" in
        tuna)
            CONDA_HOST="https://mirrors.tuna.tsinghua.edu.cn"
            PIP_INDEX="https://pypi.tuna.tsinghua.edu.cn/simple"
            ;;
        ustc)
            CONDA_HOST="https://mirrors.ustc.edu.cn"
            PIP_INDEX="https://pypi.mirrors.ustc.edu.cn/simple"
            ;;
    esac
    HF_MIRROR="https://hf-mirror.com"
}

# ──────────── GPU 探测 ────────────

detect_gpu() {
    command -v nvidia-smi &>/dev/null \
        && nvidia-smi -L 2>/dev/null | grep -q "GPU"
}

# ──────────── 连通性自检（不埋雷：源不通就 fail-fast，不拖到 conda create 才崩）──

# 能拿到任意 HTTP 响应即视为可达；curl 超时/连接失败（http_code=000）视为不通。
probe_url() {
    local url="$1" code
    code=$(curl -s -o /dev/null --connect-timeout 10 --max-time 25 \
        -w "%{http_code}" "$url" 2>/dev/null) || true
    [[ -n "$code" && "$code" != "000" ]]
}

connectivity_check() {
    local conda_probe="${CONDA_HOST}/anaconda/pkgs/main/noarch/repodata.json"
    local pip_probe="${PIP_INDEX}/"
    local failed=false

    log "连通性自检（镜像源=${CN_MIRROR}）..."
    if probe_url "$conda_probe"; then
        log "  conda 镜像可达: ${CONDA_HOST}/anaconda"
    else
        err "  conda 镜像不可达: $conda_probe"
        failed=true
    fi
    if probe_url "$pip_probe"; then
        log "  pip 镜像可达: ${PIP_INDEX}"
    else
        err "  pip 镜像不可达: $pip_probe"
        failed=true
    fi

    if $failed; then
        err "镜像源不通。请检查网络，或换源重试：--mirror=ustc（或 tuna）"
        exit 1
    fi
}

# ──────────── 临时 condarc（进程内生效，不碰 ~/.condarc）────────────

TMP_CONDARC=""
cleanup() { [[ -n "$TMP_CONDARC" ]] && rm -f "$TMP_CONDARC"; }
trap cleanup EXIT INT TERM

write_temp_condarc() {
    TMP_CONDARC="$(mktemp "${TMPDIR:-/tmp}/docrestore-condarc.XXXXXX")"
    # default_channels 重定向 defaults 到镜像 → 绕开 repo.anaconda.com 与 ToS；
    # custom_channels 让 `-c nvidia`（server 装 cuda-toolkit）也走镜像。
    cat > "$TMP_CONDARC" <<EOF
channels:
  - defaults
show_channel_urls: true
default_channels:
  - ${CONDA_HOST}/anaconda/pkgs/main
  - ${CONDA_HOST}/anaconda/pkgs/r
custom_channels:
  nvidia: ${CONDA_HOST}/anaconda/cloud
  pytorch: ${CONDA_HOST}/anaconda/cloud
  conda-forge: ${CONDA_HOST}/anaconda/cloud
EOF
    export CONDARC="$TMP_CONDARC"
    log "已生成临时 condarc: $TMP_CONDARC（CONDARC 指向它，未改 ~/.condarc）"
}

export_pip_mirror() {
    export PIP_INDEX_URL="$PIP_INDEX"
    export PIP_DISABLE_PIP_VERSION_CHECK=1
    export HF_ENDPOINT="$HF_MIRROR"
    log "已 export PIP_INDEX_URL=$PIP_INDEX_URL"
    log "已 export HF_ENDPOINT=$HF_ENDPOINT"
    if $INSTALL_FRONTEND; then
        # npm 子进程继承，setup_frontend.sh 的 npm install 走国内源。
        export npm_config_registry="$NPM_REGISTRY"
        log "已 export npm_config_registry=$npm_config_registry"
    fi
}

# ──────────── 主流程 ────────────

main() {
    echo -e "${CYAN}"
    echo "=========================================="
    echo " DocRestore 中国大陆镜像环境配置"
    echo "=========================================="
    echo -e "${NC}"

    resolve_mirror
    connectivity_check
    write_temp_condarc
    export_pip_mirror

    # server 需 NVIDIA GPU（flash-attn 源码编译 + vllm）；无 GPU 默认跳过，不埋雷。
    if $INSTALL_SERVER && ! detect_gpu; then
        if $FORCE_SERVER; then
            warn "未探测到 NVIDIA GPU，但 --force-server 已指定，仍尝试装 server"
            warn "（flash-attn 源码编译大概率失败，且 VL server 运行需 GPU）"
        else
            warn "未探测到 NVIDIA GPU → 跳过 GPU VL server（ppocr_vlm）。"
            warn "cpu_structure 低硬件档不需要 server；如确需强装用 --force-server。"
            INSTALL_SERVER=false
        fi
    fi

    export PADDLE_VARIANT   # 透传给 setup_paddle_ocr.sh 的 client 安装

    if $INSTALL_BACKEND; then
        log "▶ 安装后端环境 docrestore ..."
        bash "$SCRIPT_DIR/setup_backend.sh"
    fi

    if $INSTALL_SERVER || $INSTALL_CLIENT; then
        local paddle_args=()
        if $INSTALL_SERVER && ! $INSTALL_CLIENT; then
            paddle_args+=("--server-only")
        elif $INSTALL_CLIENT && ! $INSTALL_SERVER; then
            paddle_args+=("--client-only")
        fi
        log "▶ 安装 PaddleOCR 环境（paddle 变体=${PADDLE_VARIANT}）..."
        # 空数组 + set -u 在旧版 bash 会报 unbound；按长度分支规避。
        if [[ ${#paddle_args[@]} -gt 0 ]]; then
            bash "$SCRIPT_DIR/setup_paddle_ocr.sh" "${paddle_args[@]}"
        else
            bash "$SCRIPT_DIR/setup_paddle_ocr.sh"
        fi
    fi

    if $INSTALL_FRONTEND; then
        log "▶ 安装前端环境（Node.js/npm，registry=${NPM_REGISTRY}）..."
        bash "$SCRIPT_DIR/setup_frontend.sh"
    fi

    echo ""
    echo -e "${CYAN}=========================================="
    echo " 中国大陆镜像安装完成！"
    echo -e "==========================================${NC}"
    echo ""
    echo "启用 cpu_structure 低硬件保插图模式（实机测试）："
    if $INSTALL_FRONTEND; then
        echo "  DOCRESTORE_OCR_ACCELERATION_PROFILE=cpu_structure ./scripts/start.sh all"
        echo "  （已装前端；start.sh all 会一并起前端页面）"
    else
        echo "  DOCRESTORE_OCR_ACCELERATION_PROFILE=cpu_structure ./scripts/start.sh backend"
        echo "  （如需前端页面：先 bash scripts/setup_cn.sh --with-frontend，再 start.sh all）"
    fi
    echo ""
    echo "首次跑 OCR 会下载甜点档模型（PP-DocLayout_plus-L / PP-OCRv6_medium_*，"
    echo "走百度 BOS，国内可达）；VL server 模型走 HF_ENDPOINT=$HF_MIRROR。"
    echo ""
}

main

