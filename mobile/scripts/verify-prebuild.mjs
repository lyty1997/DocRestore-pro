// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const mobileRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const androidRoot = join(mobileRoot, 'android');
const profile = process.env.DOCRESTORE_ANDROID_PROFILE ?? 'baseline';
const localNetworkPermission = 'android.permission.ACCESS_LOCAL_NETWORK';

function read(path) {
  return readFileSync(path, 'utf8');
}

function requireText(source, expected, path) {
  if (!source.includes(expected)) {
    throw new Error(`${path} 缺少安全基线：${expected}`);
  }
}

const mainManifestPath = join(
  androidRoot,
  'app',
  'src',
  'main',
  'AndroidManifest.xml',
);
const mainManifest = read(mainManifestPath);
requireText(mainManifest, 'android:allowBackup="false"', mainManifestPath);
requireText(
  mainManifest,
  'android:usesCleartextTraffic="false"',
  mainManifestPath,
);

const wrapperPropertiesPath = join(
  androidRoot,
  'gradle',
  'wrapper',
  'gradle-wrapper.properties',
);
const wrapperProperties = read(wrapperPropertiesPath);
requireText(
  wrapperProperties,
  'distributionUrl=https\\://services.gradle.org/distributions/gradle-9.3.1-bin.zip',
  wrapperPropertiesPath,
);
requireText(
  wrapperProperties,
  'distributionSha256Sum=b266d5ff6b90eada6dc3b20cb090e3731302e553a27c5d3e4df1f0d76beaff06',
  wrapperPropertiesPath,
);
requireText(wrapperProperties, 'networkTimeout=120000', wrapperPropertiesPath);

if (profile === 'api37-probe') {
  requireText(mainManifest, localNetworkPermission, mainManifestPath);
} else if (mainManifest.includes(localNetworkPermission)) {
  throw new Error('baseline profile 不得提前申请 ACCESS_LOCAL_NETWORK');
}

for (const variant of ['debug', 'debugOptimized']) {
  const variantRoot = join(androidRoot, 'app', 'src', variant);
  const manifestPath = join(variantRoot, 'AndroidManifest.xml');
  const manifest = read(manifestPath);
  const configPath = join(
    variantRoot,
    'res',
    'xml',
    'docrestore_debug_network_security_config.xml',
  );
  const networkConfig = read(configPath);

  requireText(manifest, 'android:usesCleartextTraffic="false"', manifestPath);
  requireText(
    manifest,
    'android:networkSecurityConfig="@xml/docrestore_debug_network_security_config"',
    manifestPath,
  );
  requireText(
    networkConfig,
    '<base-config cleartextTrafficPermitted="false" />',
    configPath,
  );
  requireText(networkConfig, '>localhost</domain>', configPath);
}

console.log(`Android ${profile} prebuild 安全基线验证通过`);
