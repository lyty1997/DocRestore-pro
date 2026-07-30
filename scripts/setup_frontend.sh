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

# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
#
# This file contains material from the public DocRestore baseline at
# 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
# DocRestore Pro modifications made after 2026-07-03 are proprietary.

# DocRestore 前端环境配置脚本
#
# 把 Node.js/npm 装进后端 conda 环境（默认 docrestore），再安装前端依赖。
# 无需系统级 Node/sudo：start.sh 起前端时已激活该 conda 环境，npm/npx 即在 PATH。
#
# 用法：
#   ./scripts/setup_frontend.sh              # 装 nodejs 到 docrestore + npm install
#   ./scripts/setup_frontend.sh --env=NAME   # 装到指定 conda 环境
#   ./scripts/setup_frontend.sh --node=22    # 指定 nodejs 大版本
#   ./scripts/setup_frontend.sh --help
#
# 环境变量：
#   FRONTEND_CONDA_ENV  目标 conda 环境（默认 docrestore）
#   NODE_VERSION        nodejs 大版本（默认 22，对齐 CI）
#   npm_config_registry npm registry（大陆网络可设 https://registry.npmmirror.com）

set -euo pipefail

# ──────────── 定位项目根目录 ────────────

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
cd "$PROJECT_ROOT"

# ──────────── 默认值 ────────────

FRONTEND_CONDA_ENV="${FRONTEND_CONDA_ENV:-docrestore}"
NODE_VERSION="${NODE_VERSION:-22}"

# ──────────── 颜色输出 ────────────

RED='\033[0;31m'
GREEN='\033[0;32m'
CYAN='\033[0;36m'
NC='\033[0m'

log()  { echo -e "${GREEN}[setup-fe]${NC} $*"; }
err()  { echo -e "${RED}[error]${NC} $*" >&2; }

# ──────────── 参数解析 ────────────

for arg in "$@"; do
    case "$arg" in
        --env=*)  FRONTEND_CONDA_ENV="${arg#*=}" ;;
        --node=*) NODE_VERSION="${arg#*=}" ;;
        --help|-h)
            echo "用法: $0 [--env=NAME] [--node=VERSION] [--help]"
            echo ""
            echo "把 Node.js ${NODE_VERSION} 装进 conda 环境 ${FRONTEND_CONDA_ENV}，"
            echo "再运行 npm install 安装前端依赖。"
            echo ""
            echo "大陆网络用国内 npm 源：npm_config_registry=https://registry.npmmirror.com"
            exit 0
            ;;
        *)
            err "未知参数: $arg"
            exit 1
            ;;
    esac
done

# ──────────── 检测 conda ────────────

detect_conda() {
    if command -v conda &>/dev/null; then
        CONDA_BIN="conda"
    elif command -v mamba &>/dev/null; then
        CONDA_BIN="mamba"
    else
        err "未找到 conda 或 mamba，请先安装 Miniconda/Anaconda"
        exit 1
    fi
    CONDA_BASE=$($CONDA_BIN info --base 2>/dev/null)
    # shellcheck source=/dev/null
    source "$CONDA_BASE/etc/profile.d/conda.sh"
}

# ──────────── 主流程 ────────────

main() {
    echo -e "${CYAN}"
    echo "=========================================="
    echo " DocRestore 前端环境配置"
    echo "=========================================="
    echo -e "${NC}"

    detect_conda

    # 目标环境需已存在（Node 装进后端环境，供 start.sh 起前端时用）。
    if ! conda env list 2>/dev/null | grep -q "^${FRONTEND_CONDA_ENV} "; then
        err "conda 环境 ${FRONTEND_CONDA_ENV} 不存在，请先运行 scripts/setup_backend.sh"
        exit 1
    fi

    log "安装 Node.js ${NODE_VERSION} 到 conda 环境 ${FRONTEND_CONDA_ENV}（conda-forge）..."
    $CONDA_BIN install -n "$FRONTEND_CONDA_ENV" -c conda-forge \
        "nodejs=${NODE_VERSION}" -y

    log "验证 npm ..."
    if ! conda run -n "$FRONTEND_CONDA_ENV" npm --version; then
        err "npm 安装后仍不可用，请检查 conda-forge nodejs 是否装成功"
        exit 1
    fi

    log "安装前端依赖（registry=${npm_config_registry:-默认}）..."
    conda run -n "$FRONTEND_CONDA_ENV" --no-capture-output \
        bash -c "cd '$PROJECT_ROOT/frontend' && npm install"

    echo ""
    echo -e "${CYAN}=========================================="
    echo " 前端环境安装完成！"
    echo -e "==========================================${NC}"
    echo ""
    echo "启动完整服务（后端 + 前端）："
    echo "  ./scripts/start.sh all"
    echo ""
}

main
