// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

const { existsSync, mkdirSync, readFileSync, writeFileSync } = require('node:fs');
const { join } = require('node:path');

const { withDangerousMod } = require('@expo/config-plugins');

const {
  DEBUG_CLEARTEXT_DOMAINS,
} = require('./restrictedDebugNetworkPolicy.cjs');

const DEBUG_VARIANTS = ['debug', 'debugOptimized'];
const NETWORK_CONFIG_NAME = 'docrestore_debug_network_security_config';
const NETWORK_CONFIG = `<?xml version="1.0" encoding="utf-8"?>
<!--
SPDX-FileCopyrightText: 2026 lyty1997
SPDX-License-Identifier: LicenseRef-DocRestore-Commercial
-->
<network-security-config>
    <base-config cleartextTrafficPermitted="false" />
    <domain-config cleartextTrafficPermitted="true">
${DEBUG_CLEARTEXT_DOMAINS.map(
  (domain) => `        <domain includeSubdomains="false">${domain}</domain>`,
).join('\n')}
    </domain-config>
</network-security-config>
`;

function restrictDebugManifest(manifestPath) {
  if (!existsSync(manifestPath)) {
    throw new Error(`Expo prebuild 未生成预期的 debug manifest：${manifestPath}`);
  }

  const source = readFileSync(manifestPath, 'utf8');
  if (source.includes(`android:networkSecurityConfig="@xml/${NETWORK_CONFIG_NAME}"`)) {
    return source;
  }
  if (!source.includes('android:usesCleartextTraffic="true"')) {
    throw new Error(`Expo debug manifest 结构已变化，拒绝静默放宽网络策略：${manifestPath}`);
  }
  if (!source.includes('tools:replace="android:usesCleartextTraffic"')) {
    throw new Error(`Expo debug manifest 缺少预期 tools:replace：${manifestPath}`);
  }

  return source.replace(
    'android:usesCleartextTraffic="true"',
    `android:networkSecurityConfig="@xml/${NETWORK_CONFIG_NAME}" android:usesCleartextTraffic="false"`,
  );
}

function withRestrictedDebugNetwork(config) {
  return withDangerousMod(config, [
    'android',
    (modConfig) => {
      const androidRoot = modConfig.modRequest.platformProjectRoot;
      for (const variant of DEBUG_VARIANTS) {
        const variantRoot = join(androidRoot, 'app', 'src', variant);
        const manifestPath = join(variantRoot, 'AndroidManifest.xml');
        const resourceRoot = join(variantRoot, 'res', 'xml');
        const restrictedManifest = restrictDebugManifest(manifestPath);

        writeFileSync(manifestPath, restrictedManifest, 'utf8');
        mkdirSync(resourceRoot, { recursive: true });
        writeFileSync(
          join(resourceRoot, `${NETWORK_CONFIG_NAME}.xml`),
          NETWORK_CONFIG,
          'utf8',
        );
      }
      return modConfig;
    },
  ]);
}

module.exports = withRestrictedDebugNetwork;
