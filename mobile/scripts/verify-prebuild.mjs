// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

import { existsSync, readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import prebuildSecurityPolicy from './prebuildSecurityPolicy.cjs';

const {
  requireApplicationAttribute,
  requireExactDebugNetworkConfig,
  requireNoApplicationAttribute,
  requireNoOverlayApplicationAttribute,
} = prebuildSecurityPolicy;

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
requireApplicationAttribute(
  mainManifest,
  'android:allowBackup',
  'false',
  mainManifestPath,
);
requireApplicationAttribute(
  mainManifest,
  'android:usesCleartextTraffic',
  'false',
  mainManifestPath,
);
requireNoApplicationAttribute(
  mainManifest,
  'android:networkSecurityConfig',
  mainManifestPath,
);

for (const variant of ['main', 'release']) {
  const variantRoot = join(androidRoot, 'app', 'src', variant);
  const configPath = join(
    variantRoot,
    'res',
    'xml',
    'docrestore_debug_network_security_config.xml',
  );
  if (existsSync(configPath)) {
    throw new Error(`${configPath} 只允许出现在 debug variant`);
  }
  const manifestPath = join(variantRoot, 'AndroidManifest.xml');
  if (variant === 'release' && existsSync(manifestPath)) {
    const manifest = read(manifestPath);
    requireNoOverlayApplicationAttribute(
      manifest,
      'android:networkSecurityConfig',
      manifestPath,
    );
    requireNoOverlayApplicationAttribute(
      manifest,
      'android:usesCleartextTraffic',
      manifestPath,
    );
  }
}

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

  requireApplicationAttribute(
    manifest,
    'android:usesCleartextTraffic',
    'false',
    manifestPath,
  );
  requireApplicationAttribute(
    manifest,
    'android:networkSecurityConfig',
    '@xml/docrestore_debug_network_security_config',
    manifestPath,
  );
  requireExactDebugNetworkConfig(networkConfig, configPath);
}

console.log(`Android ${profile} prebuild 安全基线验证通过`);
