// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

import { readFileSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import androidManifestPolicy from './androidManifestPolicy.cjs';

const { validateCapabilityManifest } = androidManifestPolicy;

const mobileRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const mode = process.argv[2];
if (mode !== 'app' && mode !== 'instrumentation') {
  throw new Error('manifest verifier mode 只允许 app 或 instrumentation');
}

const gradlePropertiesPath = join(mobileRoot, 'android', 'gradle.properties');
const gradleProperties = readFileSync(gradlePropertiesPath, 'utf8');
const targetMatches = [
  ...gradleProperties.matchAll(/^android\.targetSdkVersion=(\d+)$/gmu),
];
if (targetMatches.length !== 1) {
  throw new Error(`${gradlePropertiesPath} 必须恰有一个 android.targetSdkVersion`);
}
const targetSdk = Number(targetMatches[0]?.[1]);
if (targetSdk !== 36 && targetSdk !== 37) {
  throw new Error(`${gradlePropertiesPath} 的 target SDK 不属于已冻结 profile`);
}

const manifestPath = mode === 'app'
  ? join(
      mobileRoot,
      'android',
      'app',
      'build',
      'intermediates',
      'packaged_manifests',
      'debug',
      'processDebugManifestForPackage',
      'AndroidManifest.xml',
    )
  : join(
      mobileRoot,
      'modules',
      'docrestore-platform',
      'android',
      'build',
      'intermediates',
      'packaged_manifests',
      'debugAndroidTest',
      'processDebugAndroidTestManifest',
      'AndroidManifest.xml',
    );

validateCapabilityManifest(
  readFileSync(manifestPath, 'utf8'),
  {
    expectedPackage: mode === 'app'
      ? 'com.docrestore.mobile'
      : 'com.docrestore.platform.test',
    expectedTargetSdk: targetSdk,
    expectLocalNetworkPermission: targetSdk === 37,
    ...(mode === 'instrumentation'
      ? { instrumentationTargetPackage: 'com.docrestore.platform.test' }
      : {}),
  },
  manifestPath,
);

console.log(`Android ${targetSdk} ${mode} packaged manifest 能力契约验证通过`);
