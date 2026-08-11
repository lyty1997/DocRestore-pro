<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->

# 测试数据规则

- 测试图片路径为 `test_images/`，必须兼容 `.JPG`、`.jpg` 等后缀大小写。
- 禁止在代码、测试或文档中写死特定数据集标识符或正文关键字，例如相机文件名前缀 `DSC*`。
- 需要断言输出包含关键内容时，必须从当前输入派生关键行或关键短语，而不是断言固定字符串。
