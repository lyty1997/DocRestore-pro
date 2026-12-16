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

"""结构化 PII 正则检测测试"""

from __future__ import annotations

import json
import shutil
import subprocess
from itertools import product
from pathlib import Path

import pytest

from docrestore.pipeline.config import PIIConfig
from docrestore.privacy.markup import markdown_blocks
from docrestore.privacy.patterns import (
    redact_structured_pii,
    redact_tokens_only_pii,
)


def test_html_table_does_not_hide_the_next_column_or_literal_range() -> None:
    first = "<table><tr><td>甲</td></tr></table>\n"
    second = "字段|说明\n---|---\npassword=DEMO|保留"
    cfg = PIIConfig(enable=True)
    checked, _ = redact_structured_pii(first + second, cfg)
    assert "DEMO" not in checked
    assert checked.endswith("|保留")
    for marker in ("$$", "~~~"):
        text = first + marker + "\n" + second + "\n" + marker
        blocks = markdown_blocks(text)
        assert not blocks.table_rows
        assert blocks.literal_ranges == ((len(first), len(text)),)


def test_table_rows_match_frontend_gfm_across_container_boundaries() -> None:
    """用项目预览实际安装的解析器对照表头、分隔行和数据行各自的容器。"""
    frontend = Path(__file__).resolve().parents[2] / "frontend"
    node = shutil.which("node")
    if node is None or not all((frontend / "node_modules" / name).is_dir()
                               for name in ("remark-gfm", "remark-math")):
        pytest.skip("跨解析器对照需要本地前端依赖")
    samples = [
        "\n".join((lead, a + "A | B", b + divider, c + 'Password: "one|two"'))
        for lead, prefixes in [
            ("- intro", ("", " ", "  ", "    ")),
            ("1. intro", ("", "  ", "   ", "    ")),
            ("> intro", ("", "> ", ">   ", "    ", "\t")),
            ("> - intro", ("", "> ", ">   ", "  ")),
            ("intro", ("", "  ", "    ")),
        ]
        for a, b, c in product(prefixes, repeat=3)
        for divider in ("--- | ---", "- | -")
    ]
    table = "A|B\n---|---\npassword=one|two"
    for lead in ("> ", "- ", "> - ", "> > "):
        prefix = lead.replace("- ", "  ")
        first = lead + "A|B\n" + prefix + "---|---"
        for tail in ("", "\n" + prefix + "cell|note"):
            for boundary in ("\n", "\n\n", "\nintro\n", "\n# heading\n"):
                samples.append(first + tail + boundary + table)
    for tag in (
        '<img src="images/0.png">', "</x-widget>", "<widget foo='val' />",
        "<span>inline</span>", "<widget", "<!--comment-->", "<div>", "2. item",
    ):
        for lead in ("", "> ", "- "):
            prefix = "  " if lead == "- " else lead
            samples.append(lead + ("\n" + prefix).join(
                ["A|B", "---|---", tag, "password=secret|tail"],
            ))
    for marker, close in [
        ("$$", "$$"), ("$$$ meta", "$$\n$$$$"), ("  $$ meta", "   $$"),
        ("$$", ""), ("$x$", "$x$"), ("$$x$$", "$$x$$"), ("`$$`", "`$$`"),
    ]:
        for prefix in ("", "> ", "  "):
            lines = (marker, *table.splitlines(), close)
            block = "\n".join(prefix + line for line in lines)
            samples.append(f"{table}\n{block}\n\n{table}")
    samples.extend([
        f"{table}\n[^note]: password=one|two",
        f"{table}\n[^two words]: password=one|two",
        f"{table}\n[^escaped\\]]: password=one|two",
        "[^x]: A|B\n    ---|---\n    password=one|two",
        "[^x]: A|B\n---|---\npassword=one|two",
        f"- $$\n  A|B\n  ---|---\n  password=one|two\n  $$\n\n{table}",
        f"> $$\n> A|B\n> ---|---\n> password=one|two\n\n{table}",
        f"```\n$$\n```\n{table}",
    ])
    script = """
import {json} from 'node:stream/consumers';
import {unified} from 'unified';
import parse from 'remark-parse';
import gfm from 'remark-gfm';
import math from 'remark-math';
const md = unified().use(parse).use(gfm).use(math);
function rows(node) {
  if (node.type === 'table') {
    return node.children.map((row, i) => [row.position.start.line, i === 0]);
  }
  return (node.children ?? []).flatMap(rows);
}
const samples = await json(process.stdin);
process.stdout.write(JSON.stringify(samples.map(s => rows(md.parse(s)))));
"""
    reference = subprocess.run(  # noqa: S603 — 固定本地程序，合成样本仅从 stdin 读取
        [node, "--input-type=module", "-e", script], cwd=frontend,
        input=json.dumps(samples), capture_output=True, text=True,
        check=True, timeout=30,
    )
    for source, expected in zip(samples, json.loads(reference.stdout), strict=True):
        rows = markdown_blocks(source).table_rows
        assert [[source.count("\n", 0, row.start) + 1, row.is_header]
                for row in rows] == expected, source


class TestPhoneRedaction:
    """手机号检测测试"""

    def test_standard_phone(self) -> None:
        """标准 11 位手机号"""
        cfg = PIIConfig(enable=True)
        text = "联系电话：13812345678"
        result, records = redact_structured_pii(text, cfg)
        assert "13812345678" not in result
        assert cfg.phone_placeholder in result
        assert any(r.kind == "phone" for r in records)

    def test_phone_with_86_prefix(self) -> None:
        """+86 前缀手机号"""
        cfg = PIIConfig(enable=True)
        text = "电话 +8613912345678"
        result, records = redact_structured_pii(text, cfg)
        assert "13912345678" not in result
        assert cfg.phone_placeholder in result

    def test_phone_with_spaces(self) -> None:
        """带空格/短横线的手机号"""
        cfg = PIIConfig(enable=True)
        text = "手机：139 1234 5678"
        result, records = redact_structured_pii(text, cfg)
        assert cfg.phone_placeholder in result

    def test_phone_boundary_no_match(self) -> None:
        """边界不匹配：数字前后有其他数字"""
        cfg = PIIConfig(enable=True)
        text = "编号2013912345678号"
        result, _ = redact_structured_pii(text, cfg)
        # 前后有数字，不应匹配
        assert cfg.phone_placeholder not in result

    def test_phone_disabled(self) -> None:
        """关闭手机号检测"""
        cfg = PIIConfig(enable=True, redact_phone=False)
        text = "电话：13812345678"
        result, records = redact_structured_pii(text, cfg)
        assert "13812345678" in result
        assert not any(r.kind == "phone" for r in records)


class TestEmailRedaction:
    """邮箱检测测试"""

    def test_standard_email(self) -> None:
        """标准邮箱"""
        cfg = PIIConfig(enable=True)
        text = "邮箱：user@example.com"
        result, records = redact_structured_pii(text, cfg)
        assert "user@example.com" not in result
        assert cfg.email_placeholder in result
        assert any(r.kind == "email" for r in records)

    def test_subdomain_email(self) -> None:
        """子域名邮箱"""
        cfg = PIIConfig(enable=True)
        text = "联系 test.user@mail.example.co.jp"
        result, _ = redact_structured_pii(text, cfg)
        assert cfg.email_placeholder in result

    def test_email_disabled(self) -> None:
        """关闭邮箱检测"""
        cfg = PIIConfig(enable=True, redact_email=False)
        text = "邮箱：user@example.com"
        result, _ = redact_structured_pii(text, cfg)
        assert "user@example.com" in result


class TestIDCardRedaction:
    """身份证号检测测试"""

    def test_valid_id_card(self) -> None:
        """合法 18 位身份证号"""
        cfg = PIIConfig(enable=True)
        text = "身份证：110101199003071234"
        result, records = redact_structured_pii(text, cfg)
        assert "110101199003071234" not in result
        assert cfg.id_card_placeholder in result
        assert any(r.kind == "id_card" for r in records)

    def test_id_card_with_x(self) -> None:
        """末位 X 的身份证号"""
        cfg = PIIConfig(enable=True)
        text = "证件号 11010119900307123X"
        result, _ = redact_structured_pii(text, cfg)
        assert cfg.id_card_placeholder in result

    def test_id_card_disabled(self) -> None:
        """关闭身份证检测"""
        cfg = PIIConfig(enable=True, redact_id_card=False)
        text = "身份证：110101199003071234"
        result, _ = redact_structured_pii(text, cfg)
        assert "110101199003071234" in result


class TestBankCardRedaction:
    """银行卡号检测测试"""

    def test_luhn_valid_card(self) -> None:
        """Luhn 校验通过的银行卡号"""
        cfg = PIIConfig(enable=True)
        # 4539 1488 0343 6467 是 Luhn 合法的测试卡号
        text = "卡号：4539148803436467"
        result, records = redact_structured_pii(text, cfg)
        assert "4539148803436467" not in result
        assert cfg.bank_card_placeholder in result
        assert any(r.kind == "bank_card" for r in records)

    def test_luhn_invalid_not_replaced(self) -> None:
        """Luhn 校验不通过的不替换"""
        cfg = PIIConfig(enable=True)
        text = "编号：1234567890123456"
        result, records = redact_structured_pii(text, cfg)
        assert "1234567890123456" in result
        assert not any(r.kind == "bank_card" for r in records)

    def test_card_with_spaces(self) -> None:
        """带空格的银行卡号"""
        cfg = PIIConfig(enable=True)
        text = "卡号 4539 1488 0343 6467"
        result, _ = redact_structured_pii(text, cfg)
        assert cfg.bank_card_placeholder in result


class TestProcessingOrder:
    """处理顺序测试"""

    def test_id_card_not_eaten_by_bank_card(self) -> None:
        """身份证号不被银行卡候选吞掉"""
        cfg = PIIConfig(enable=True)
        text = "证件 110101199003071234 卡号 4539148803436467"
        result, records = redact_structured_pii(text, cfg)
        assert cfg.id_card_placeholder in result
        assert cfg.bank_card_placeholder in result
        kinds = [r.kind for r in records]
        assert "id_card" in kinds
        assert "bank_card" in kinds


class TestCustomPlaceholder:
    """自定义占位符测试"""

    def test_custom_phone_placeholder(self) -> None:
        """自定义手机号占位符"""
        cfg = PIIConfig(
            enable=True,
            phone_placeholder="[PHONE]",
        )
        text = "电话 13812345678"
        result, records = redact_structured_pii(text, cfg)
        assert "[PHONE]" in result
        assert records[0].placeholder == "[PHONE]"


class TestCredentialRedaction:
    """凭据 / token 检测（label 锚定 + URL 内联 + 已知格式）"""

    def test_password_kv_keeps_label_redacts_value(self) -> None:
        """password=value 只替换 value、保留 label"""
        cfg = PIIConfig(enable=True)
        result, records = redact_structured_pii(
            "数据库 password=Secr3t!Pass 连接", cfg,
        )
        assert "Secr3t!Pass" not in result
        assert "password=" in result
        assert cfg.credential_placeholder in result
        assert any(r.kind == "credential" for r in records)

    def test_various_labels(self) -> None:
        """passwd/pwd/token/api_key/secret_key/用户名/账号 等 label 全命中"""
        cfg = PIIConfig(enable=True)
        for text in (
            "passwd: hunter2",
            "pwd=abcDEF",
            "token: someopaquevalue",
            "api_key=ABCdef123456",
            "secret_key = mysecretval",
            "用户名：zhangsan",
            "账号: 6217000010001",
        ):
            result, _ = redact_structured_pii(text, cfg)
            assert cfg.credential_placeholder in result, text

    def test_full_width_colon_and_quoted_value(self) -> None:
        """全角冒号分隔 + 引号包裹 value"""
        cfg = PIIConfig(enable=True)
        r1, _ = redact_structured_pii("密码：MyP@ss123", cfg)
        assert "MyP@ss123" not in r1
        r2, _ = redact_structured_pii('password = "my secret pass"', cfg)
        assert "my secret pass" not in r2

    @pytest.mark.parametrize(
        ("prefix", "value", "suffix"),
        [
            ("Password: ", "fixture-prefix|fixture-suffix", "\n下一行"),
            ("Password\u3000:\u3000", "fixture-prefix|fixture-suffix", "\n下一行"),
            ('password:\r\n\t  "', "fixture value", '" # 保留注释'),
            ("Password:\n  ", "fixture-prefix|fixture-suffix", "\n下一行"),
            ("password = `", "fixture value", "` 后续说明"),
            ('token = "', "https://example.test/fixture-value", '"'),
            ('```python\npassword = "', 'fixture-\\"value', '" # comment\n```'),
            ("label | note\n--- | ---\npassword=", "fixture-value", "| keep"),
            (
                "| label | note |\n| --- | --- |\n| password=",
                r"fixture\|value", "| keep |",
            ),
            ('```text\nlabel | note\n--- | ---\npassword=', "fixture|value", '\n```'),
            ("    label | note\n    --- | ---\n    password=", "fixture|value", ""),
            ("\tlabel | note\n\t--- | ---\n\tpassword=", "fixture|value", ""),
            ('label | note\n--- | ---\nsingle cell\npassword="', "fixture", " | keep"),
            ("label | note\n--- | ---\n---\npassword=", "fixture|value", ""),
            ("| label |\n---\npassword=", "fixture|value", ""),
            ("# Password: ", "fixture|value", "\n--- | ---"),
            ("> label | note\n> --- | ---\n> password=", "fixture", "| keep"),
            ("label\n| --- |\npassword=", "fixture", "|"),
            ("label | note\n--- | ---\n# Password: ", "fixture|value", "\n说明"),
            ("label | note\n--- | ---\n- Password: ", "fixture|value", "\n说明"),
            ("label | note\n--- | ---\n1. Password: ", "fixture|value", "\n说明"),
            ("password='", "fixture\\", "' # 保留注释"),
            ("password='", "fixture\\", "' make TARGET='demo'"),
            ("password='", "fixture\\", "'\tprintf '%s' ok"),
            ("password='", r"one'\''two", "' make TARGET='demo'"),
            ('- intro\nA | B\n  --- | ---\nPassword: "', "prefix|suffix", '"'),
            ('- intro\nA | B\n  --- | ---\n  Password: "', "prefix", '|note'),
            ('> intro\nA | B\n> --- | ---\nPassword: "', "prefix|suffix", '"'),
            ('> intro\nA | B\n> --- | ---\n> Password: "', "prefix", '|note'),
            ("password='", r"fixture\'value", "' # 保留注释"),
            ("password='", r"fixture\' more", "' # 保留注释"),
            ("password='", "fixture\\", "' make TARGET=' quoted argument'"),
            ("#!/bin/sh\npassword='", "fixture\\", "' printf ' first\nsecond'"),
            ("~~~sh\npassword='", "fixture\\", "' printf ' first\nsecond'\n~~~"),
            ("```python\npassword='", r"fixture\' more", "'.strip()\n```"),
            ('password="', "fixture value", "\n# 保留下一行"),
            (
                'label | note\n--- | ---\npassword="', "fixture-value",
                '| 保留 "说明"',
            ),
        ],
    )
    def test_preserves_credential_delimiters(
        self, prefix: str, value: str, suffix: str,
    ) -> None:
        """正文允许凭据含竖线，表格分隔符、引号及尾注释留在原位置。"""
        cfg = PIIConfig(enable=True)
        result, records = redact_structured_pii(prefix + value + suffix, cfg)
        assert result == prefix + cfg.credential_placeholder + suffix
        assert [record.kind for record in records] == ["credential"]
        assert records[0].count == 1
        assert redact_structured_pii(result, cfg)[0] == result

    def test_url_basic_auth(self) -> None:
        """URL 内联 user:pass@ 凭据，保留 scheme 与 host"""
        cfg = PIIConfig(enable=True)
        result, _ = redact_structured_pii(
            "克隆 https://admin:p4ssw0rd@git.example.com/repo.git", cfg,
        )
        assert "admin:p4ssw0rd" not in result
        assert "git.example.com" in result
        assert cfg.credential_placeholder in result

    def test_known_token_formats(self) -> None:
        """sk-/ghp_/AKIA/JWT 无需 label 也命中"""
        cfg = PIIConfig(enable=True)
        for text in (
            "sk-abcdefghijklmnopqrstuvwxyz0123",
            "ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZ0123",
            "AKIAIOSFODNN7EXAMPLE",
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVm",
        ):
            result, _ = redact_structured_pii(text, cfg)
            assert cfg.credential_placeholder in result, text

    def test_password_digit_value_not_misclassified_as_phone(self) -> None:
        """password=<11位数字> 归凭据而非手机号（凭据先行处理）"""
        cfg = PIIConfig(enable=True)
        result, records = redact_structured_pii("password=13800001111", cfg)
        assert "13800001111" not in result
        kinds = [r.kind for r in records]
        assert "credential" in kinds
        assert "phone" not in kinds

    def test_toggle_off(self) -> None:
        """redact_credential=False 时不替换"""
        cfg = PIIConfig(enable=True, redact_credential=False)
        result, records = redact_structured_pii("password=Secr3t", cfg)
        assert "Secr3t" in result
        assert not any(r.kind == "credential" for r in records)

    def test_no_false_positive_on_technical_text(self) -> None:
        """技术正文不应被误伤：裸 key/user/token 词、非凭据 KV 保持原样"""
        cfg = PIIConfig(enable=True)
        for text in (
            "key features of the system",
            "user manual and user space",
            "token bucket rate limiter",
            "CONFIG_DDR_FREQ=2133",
            "the public key is shared here",
        ):
            result, records = redact_structured_pii(text, cfg)
            assert result == text, f"误伤: {text!r} -> {result!r}"
            assert not any(r.kind == "credential" for r in records)


class TestHostTargetRedaction:
    """user@host 连接目标脱敏（user@IP / user@主机名，user 含人名一起脱）。"""

    def test_user_at_ip_redacted(self) -> None:
        """scp 目标 user@IP 整体脱，user（人名）也不残留。"""
        cfg = PIIConfig(enable=True)
        text = "scp perf.sample qiangming@30.21.162.200:/Users/x/perf"
        result, records = redact_structured_pii(text, cfg)
        assert "qiangming@30.21.162.200" not in result
        assert "qiangming" not in result.split(":/")[0]  # user 一起脱
        assert cfg.host_placeholder in result
        assert any(r.kind == "host" for r in records)

    def test_user_at_hostname_redacted(self) -> None:
        """无 TLD 主机名形态 user@buildbox 也脱。"""
        cfg = PIIConfig(enable=True)
        text = "ssh deploy@buildbox 部署服务"
        result, records = redact_structured_pii(text, cfg)
        assert "deploy@buildbox" not in result
        assert cfg.host_placeholder in result
        assert any(r.kind == "host" for r in records)

    def test_email_takes_precedence_over_host(self) -> None:
        """带 TLD 的 user@domain.tld 由邮箱步骤先脱（占位符是邮箱，非主机）。"""
        cfg = PIIConfig(enable=True)
        text = "联系 alice@acme.com 获取权限"
        result, records = redact_structured_pii(text, cfg)
        assert "alice@acme.com" not in result
        assert cfg.email_placeholder in result
        assert any(r.kind == "email" for r in records)
        assert not any(r.kind == "host" for r in records)

    def test_at_mention_not_redacted(self) -> None:
        """@提及 / 装饰器 / npm scope（@ 前无 user）不误伤。"""
        cfg = PIIConfig(enable=True)
        for text in (
            "cc @qiangming 看一下",
            "@staticmethod\n@property",
            "npm install @types/node",
        ):
            result, _ = redact_structured_pii(text, cfg)
            assert result == text, f"误伤: {text!r} -> {result!r}"

    def test_email_off_keeps_fqdn_but_redacts_single_label(self) -> None:
        """关 redact_email：user@FQDN（邮箱形态）保留，user@单 label 仍脱。

        host step 不收带点 FQDN（交邮箱步骤），避免把 user@a.com 误切成
        [主机地址].com；单 label 主机名无歧义照常脱。
        """
        cfg = PIIConfig(enable=True, redact_email=False)
        kept, _ = redact_structured_pii("发到 user@example.com", cfg)
        assert "user@example.com" in kept
        red, records = redact_structured_pii("ssh root@devbox", cfg)
        assert "root@devbox" not in red
        assert any(r.kind == "host" for r in records)

    def test_toggle_off(self) -> None:
        """redact_host=False 时 user@IP 保留（非私有 IP，不被 URL 步骤碰）。"""
        cfg = PIIConfig(enable=True, redact_host=False)
        text = "scp x user1@30.21.162.200:/tmp/a"
        result, records = redact_structured_pii(text, cfg)
        assert "user1@30.21.162.200" in result
        assert not any(r.kind == "host" for r in records)


class TestInternalUrlRedaction:
    """内部 URL 脱敏：私有 IP 的 URL（零配置）+ 配置域名后缀的 URL。"""

    @pytest.mark.parametrize("target", [
        "http://192.168.1.8/private", "http://[fd00::8]/private",
        "http://reader:fixture@192.168.1.8/private",
        "hidden.example.test/private", "https://hidden.example.test/private?a=1",
    ])
    def test_public_redirect_checks_each_parameter(self, target: str) -> None:
        email = "person@example.test"
        cfg = PIIConfig(enable=True, sensitive_url_domains=["hidden.example.test"])
        source = f"https://docs.example.test/?contact={email}&next={target}&view=brief"
        expected = source.replace(email, cfg.email_placeholder).replace(
            target, cfg.internal_url_placeholder,
        )
        result, records = redact_structured_pii(source, cfg)
        assert result == expected
        assert {r.kind for r in records} == {"email", "internal_url"}
        assert redact_structured_pii(result, cfg)[0] == result

    @pytest.mark.parametrize("credential", [True, False])
    def test_all_rules_stop_at_cell_boundary(self, *, credential: bool) -> None:
        cfg = PIIConfig(enable=True, redact_credential=credential)
        target = "https://192.168.1.8/13812345678"
        source = f"A|B\n---|---\n{target}|retain\nretain|{target}"
        expected = source.replace(target, cfg.internal_url_placeholder)
        result, records = redact_structured_pii(source, cfg)
        assert result == expected
        assert [(r.kind, r.count) for r in records] == [("internal_url", 2)]

    def test_domain_shaped_folder_in_public_path_is_literal(self) -> None:
        domain = "hidden.example.test"
        cfg = PIIConfig(enable=True, sensitive_url_domains=[domain])
        public = f"https://docs.example.test/samples/{domain}/192.168.1.8/schema.md"
        assert redact_structured_pii(public, cfg) == (public, [])

    def test_private_ip_url_redacted(self) -> None:
        """私有内网 IP 的 URL 零配置即脱。"""
        cfg = PIIConfig(enable=True)
        text = "访问 http://192.168.1.1/admin 后台"
        result, records = redact_structured_pii(text, cfg)
        assert "192.168.1.1" not in result
        assert cfg.internal_url_placeholder in result
        assert any(r.kind == "internal_url" for r in records)

    def test_private_ip_10_with_port(self) -> None:
        """10 段私有 IP 带端口/路径整体脱。"""
        cfg = PIIConfig(enable=True)
        text = "http://10.21.33.5:8080/dashboard"
        result, _ = redact_structured_pii(text, cfg)
        assert result == cfg.internal_url_placeholder

    def test_loopback_redacted(self) -> None:
        """回环地址 127.0.0.1 视为内部。"""
        cfg = PIIConfig(enable=True)
        text = "本地服务 http://127.0.0.1:3000 调试"
        result, _ = redact_structured_pii(text, cfg)
        assert "127.0.0.1" not in result
        assert cfg.internal_url_placeholder in result

    def test_private_ipv6_url_redacted(self) -> None:
        """[IPv6] 唯一本地地址（fd00::/8）的 URL 零配置即脱（#61）。"""
        cfg = PIIConfig(enable=True)
        text = "内网 http://[fd00::1]/path 服务"
        result, records = redact_structured_pii(text, cfg)
        assert "fd00::1" not in result
        assert cfg.internal_url_placeholder in result
        assert any(r.kind == "internal_url" for r in records)

    def test_loopback_ipv6_url_redacted(self) -> None:
        """[::1] 回环 IPv6 视为内部，带端口整体脱。"""
        cfg = PIIConfig(enable=True)
        text = "http://[::1]:8080/admin"
        result, _ = redact_structured_pii(text, cfg)
        assert result == cfg.internal_url_placeholder

    def test_public_ipv6_url_preserved(self) -> None:
        """公网 IPv6（Cloudflare DNS，全局单播）不误伤。"""
        cfg = PIIConfig(enable=True)
        text = "公网 DNS http://[2606:4700:4700::1111]/dns-query 查询"
        result, records = redact_structured_pii(text, cfg)
        assert result == text
        assert not any(r.kind == "internal_url" for r in records)

    def test_configured_domain_redacted(self) -> None:
        """host 命中配置的敏感域名后缀 → 整条 URL（含路径）脱。"""
        cfg = PIIConfig(enable=True, sensitive_url_domains=["antfin.com"])
        text = "见 aliyuque.antfin.com/theadiotsw/linuxsdk/abc#meeting"
        result, records = redact_structured_pii(text, cfg)
        assert "antfin.com" not in result
        assert "theadiotsw" not in result  # 路径里的作者 handle 一起脱
        assert cfg.internal_url_placeholder in result
        assert any(r.kind == "internal_url" for r in records)

    def test_domain_suffixes_and_delimited_address_ranges(self) -> None:
        domain = "corp.example"
        cfg = PIIConfig(enable=True, sensitive_url_domains=[domain])
        source = f"NO_PROXY=.{domain},*.{domain},other.example,uncorp.example"
        assert redact_structured_pii(source, cfg)[0] == source.replace(
            "." + domain, "." + cfg.internal_url_placeholder,
        )
        left, right = "[fd00::1]", "[fd00::3]"
        public = "[2606:4700:4700::1111]"
        source = f"{left}-{right} {public}-{right} app-10.0.0.1.example"
        expected = source.replace(left, cfg.internal_url_placeholder).replace(
            right, cfg.internal_url_placeholder,
        )
        assert redact_structured_pii(source, cfg)[0] == expected

    def test_subdomain_match(self) -> None:
        """配置 antfin.com 时其子域 wiki.antfin.com 也命中。"""
        cfg = PIIConfig(enable=True, sensitive_url_domains=["antfin.com"])
        text = "http://wiki.antfin.com/page/123"
        result, _ = redact_structured_pii(text, cfg)
        assert result == cfg.internal_url_placeholder

    def test_redacts_entire_link_when_path_contains_phone(self) -> None:
        """短命中不能截断整条敏感链接，也不能吞掉 Markdown 链接定界符。"""
        domain = "private.example.test"
        phone = "13912345678"
        cfg = PIIConfig(enable=True, sensitive_url_domains=[domain])
        prefix, suffix = "[内部说明](", ") 后续正文"
        url = f"https://{domain}/records/{phone}/details"
        result, records = redact_structured_pii(prefix + url + suffix, cfg)
        assert result == prefix + cfg.internal_url_placeholder + suffix
        assert [record.kind for record in records] == ["internal_url"]
        assert records[0].count == 1

    def test_redacts_email_autolink_without_consuming_brackets(self) -> None:
        """自动链接本身不豁免已明确命中的邮箱。"""
        cfg = PIIConfig(enable=True)
        email = "person@example.test"
        source = f"发信给 <{email}> 或 [联系](mailto:{email})。"
        result, _ = redact_structured_pii(source, cfg)
        assert result == source.replace(email, cfg.email_placeholder)

    @pytest.mark.parametrize("key", ["", "Password: "])
    @pytest.mark.parametrize("ticks", ["`", "``"])
    def test_internal_url_preserves_code_delimiters(self, key: str, ticks: str) -> None:
        """内部 URL 命中不会吞掉行内代码的闭合反引号。"""
        cfg = PIIConfig(enable=True)
        url = "https://192.168.1.1/fixture-path"
        prefix, suffix = key + ticks, ticks + " 保留说明"
        result, _ = redact_structured_pii(prefix + url + suffix, cfg)
        placeholder = (
            cfg.credential_placeholder if key else cfg.internal_url_placeholder
        )
        assert result == prefix + placeholder + suffix

    def test_public_url_preserved(self) -> None:
        """非私有 / 非配置域名的公网链接不动。"""
        cfg = PIIConfig(enable=True, sensitive_url_domains=["antfin.com"])
        for text in (
            "https://github.com/torvalds/linux 开源",
            "参考 stackoverflow.com 上的答案",
            "config.json v1.2.3 已发布",
        ):
            result, records = redact_structured_pii(text, cfg)
            assert result == text, f"误伤: {text!r} -> {result!r}"
            assert not any(r.kind == "internal_url" for r in records)

    def test_unconfigured_domain_preserved(self) -> None:
        """默认空域名列表时，公网内部平台域名不脱（须显式配置才生效）。"""
        cfg = PIIConfig(enable=True)
        text = "见 aliyuque.antfin.com/theadiotsw/abc"
        result, _ = redact_structured_pii(text, cfg)
        assert result == text

    def test_toggle_off(self) -> None:
        """redact_internal_url=False 时私有 IP URL 不脱。"""
        cfg = PIIConfig(enable=True, redact_internal_url=False)
        text = "http://192.168.1.1/admin"
        result, records = redact_structured_pii(text, cfg)
        assert "192.168.1.1" in result
        assert not any(r.kind == "internal_url" for r in records)


class TestTokensOnlyRedaction:
    """``redact_tokens_only_pii``：仅高置信密钥 token，不碰 KV/手机/邮箱等（S2）。"""

    def test_redacts_high_confidence_tokens(self) -> None:
        """sk- / AKIA / JWT 三类高置信密钥都脱，记为 credential。"""
        cfg = PIIConfig(enable=True)
        text = (
            "openai sk-abcdefghijklmnopqrstuvwxyz0123 "
            "aws AKIAIOSFODNN7EXAMPLE jwt "
            "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3OCJ9.SflKxwRJSMeKKF2QT4"
        )
        result, records = redact_tokens_only_pii(text, cfg)
        assert "sk-abcdefghijklmnopqrstuvwxyz0123" not in result
        assert "AKIAIOSFODNN7EXAMPLE" not in result
        assert "eyJhbGciOiJIUzI1NiJ9" not in result
        assert cfg.credential_placeholder in result
        assert any(r.kind == "credential" for r in records)

    def test_keeps_kv_credential_and_code(self) -> None:
        """KV 凭据正则不跑 → ``password = get_secret()`` 不被改坏（核心收益）。"""
        cfg = PIIConfig(enable=True)
        text = "password = get_secret()"
        result, records = redact_tokens_only_pii(text, cfg)
        assert result == text
        assert records == []

    def test_keeps_phone_email_card(self) -> None:
        """手机/邮箱/银行卡（非 token PII）一律保留 —— 与 full 的差异点。"""
        cfg = PIIConfig(enable=True)
        text = "13812345678 dev@corp.example 6222021234567890123"
        result, _ = redact_tokens_only_pii(text, cfg)
        assert result == text

    def test_toggle_off_redact_credential(self) -> None:
        """redact_credential=False 时连高置信 token 也不脱（token 属凭据类）。"""
        cfg = PIIConfig(enable=True, redact_credential=False)
        text = "key sk-abcdefghijklmnopqrstuvwxyz0123"
        result, records = redact_tokens_only_pii(text, cfg)
        assert "sk-abcdefghijklmnopqrstuvwxyz0123" in result
        assert records == []
