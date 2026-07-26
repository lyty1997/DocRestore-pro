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

"""进程管理抽象层：契约见 ``base``，POSIX 实现见 ``posix``。

设计文档：``docs/zh/backend/process-supervisor.md``。
Windows（Job Object）实现属 P1 #13，本包只保证接口形状能容纳它。
"""
