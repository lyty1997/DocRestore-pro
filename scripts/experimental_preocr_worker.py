#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 lyty1997
# SPDX-License-Identifier: Apache-2.0

"""兼容从源码直接使用隔离 Paddle 解释器调试画布 worker。"""

import os
import sys
from pathlib import Path

if __name__ == "__main__":
    worker = Path(__file__).resolve().parents[1] / "backend/docrestore/canvas/paddle_worker.py"
    os.execv(sys.executable, [sys.executable, str(worker), *sys.argv[1:]])  # noqa: S606
