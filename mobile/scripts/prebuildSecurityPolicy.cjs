// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

const EXPECTED_DEBUG_NETWORK_CONFIG = `<?xml version="1.0" encoding="utf-8"?>
<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->
<network-security-config>
    <base-config cleartextTrafficPermitted="false" />
    <domain-config cleartextTrafficPermitted="true">
        <domain includeSubdomains="false">localhost</domain>
        <domain includeSubdomains="false">127.0.0.1</domain>
    </domain-config>
</network-security-config>
`;

function escapeRegExp(value) {
  return value.replace(/[.*+?^${}()|[\]\\]/gu, '\\$&');
}

function withoutXmlComments(source, path) {
  const uncommented = source.replace(/<!--[\s\S]*?-->/gu, '');
  if (uncommented.includes('<!--') || uncommented.includes('-->')) {
    throw new Error(`${path} 包含无法验证的 XML 注释`);
  }
  return uncommented;
}

function applicationStartTags(source, path) {
  const uncommented = withoutXmlComments(source, path);
  return [...uncommented.matchAll(/<application(?=\s|>)[^>]*>/gu)];
}

function requireApplicationStartTag(source, path, allowAbsent) {
  const applications = applicationStartTags(source, path);
  if (applications.length === 0 && allowAbsent) {
    return null;
  }
  if (applications.length !== 1) {
    throw new Error(`${path} 必须恰有一个 application 元素`);
  }
  return applications[0]?.[0] ?? null;
}

function attributeValues(startTag, name) {
  const pattern = new RegExp(
    `(?:^|\\s)${escapeRegExp(name)}\\s*=\\s*(["'])([\\s\\S]*?)\\1`,
    'gu',
  );
  return [...startTag.matchAll(pattern)].map((attribute) => attribute[2]);
}

function attributeValuesByLocalName(startTag, name) {
  const localName = name.includes(':') ? name.slice(name.lastIndexOf(':') + 1) : name;
  const pattern = new RegExp(
    `(?:^|\\s)(?:[^\\s=<>"'/:]+:)?${escapeRegExp(localName)}` +
      `\\s*=\\s*(["'])([\\s\\S]*?)\\1`,
    'gu',
  );
  return [...startTag.matchAll(pattern)].map((attribute) => attribute[2]);
}

function requireApplicationAttribute(source, name, expected, path) {
  const application = requireApplicationStartTag(source, path, false);
  const startTag = application ?? '';
  const actual = attributeValues(startTag, name);
  const localActual = attributeValuesByLocalName(startTag, name);
  if (
    actual.length !== 1 ||
    actual[0] !== expected ||
    localActual.length !== 1 ||
    localActual[0] !== expected
  ) {
    throw new Error(`${path} 缺少安全基线属性：${name}=${expected}`);
  }
}

function requireNoApplicationAttribute(source, name, path) {
  const application = requireApplicationStartTag(source, path, false);
  if (attributeValuesByLocalName(application ?? '', name).length !== 0) {
    throw new Error(`${path} 不得声明 ${name}`);
  }
}

function requireNoOverlayApplicationAttribute(source, name, path) {
  const application = requireApplicationStartTag(source, path, true);
  if (
    application !== null &&
    attributeValuesByLocalName(application, name).length !== 0
  ) {
    throw new Error(`${path} 不得声明 ${name}`);
  }
}

function requireExactDebugNetworkConfig(source, path) {
  if (source !== EXPECTED_DEBUG_NETWORK_CONFIG) {
    throw new Error(`${path} 不符合精确 debug Network Security Config 基线`);
  }
}

module.exports = {
  requireApplicationAttribute,
  requireExactDebugNetworkConfig,
  requireNoApplicationAttribute,
  requireNoOverlayApplicationAttribute,
};
