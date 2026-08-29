// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';
import { z } from 'zod';

const mobileRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(import.meta.url);

interface ManifestOptions {
  readonly expectedPackage: string;
  readonly expectedTargetSdk: number;
  readonly expectLocalNetworkPermission: boolean;
  readonly instrumentationTargetPackage?: string;
}

const policySchema = z.object({
  validateCapabilityManifest: z.custom<
    (source: string, options: ManifestOptions, path: string) => void
  >((value) => typeof value === 'function'),
});

function manifestFixture(
  targetSdk: 36 | 37,
  instrumentation = false,
): string {
  const packageName = instrumentation
    ? 'com.docrestore.platform.test'
    : 'com.docrestore.mobile';
  const localNetworkPermission = targetSdk === 37
    ? '  <uses-permission android:name="android.permission.ACCESS_LOCAL_NETWORK" />\n'
    : '';
  const instrumentationElement = instrumentation
    ? `  <instrumentation
      android:name="androidx.test.runner.AndroidJUnitRunner"
      android:targetPackage="com.docrestore.platform.test" />\n`
    : '';

  return `<manifest xmlns:android="http://schemas.android.com/apk/res/android"
    package="${packageName}">
  <uses-sdk android:targetSdkVersion="${String(targetSdk)}" />
  <uses-feature android:name="android.hardware.camera.any" android:required="false" />
  <uses-feature android:name="android.hardware.camera" android:required="false" />
  <uses-feature android:name="android.hardware.camera.autofocus" android:required="false" />
  <uses-permission android:name="android.permission.FOREGROUND_SERVICE" />
  <uses-permission android:name="android.permission.FOREGROUND_SERVICE_DATA_SYNC" />
${localNetworkPermission}${instrumentationElement}  <application>
    <service
      android:name="androidx.work.impl.foreground.SystemForegroundService"
      android:foregroundServiceType="dataSync" />
  </application>
</manifest>`;
}

function optionsFor(
  targetSdk: 36 | 37,
  instrumentation = false,
): ManifestOptions {
  return {
    expectedPackage: instrumentation
      ? 'com.docrestore.platform.test'
      : 'com.docrestore.mobile',
    expectedTargetSdk: targetSdk,
    expectLocalNetworkPermission: targetSdk === 37,
    ...(instrumentation
      ? { instrumentationTargetPackage: 'com.docrestore.platform.test' }
      : {}),
  };
}

describe('Android merged manifest capability policy', () => {
  const module: unknown = require(
    join(mobileRoot, 'scripts', 'androidManifestPolicy.cjs'),
  );
  const { validateCapabilityManifest } = policySchema.parse(module);

  it('accepts both frozen profiles for app and instrumentation packages', () => {
    for (const targetSdk of [36, 37] as const) {
      expect(() => {
        validateCapabilityManifest(
          manifestFixture(targetSdk),
          optionsFor(targetSdk),
          `app-${String(targetSdk)}.xml`,
        );
      }).not.toThrow();
      expect(() => {
        validateCapabilityManifest(
          manifestFixture(targetSdk, true),
          optionsFor(targetSdk, true),
          `test-${String(targetSdk)}.xml`,
        );
      }).not.toThrow();
    }
  });

  it('rejects implicit camera filters and an incomplete foreground service', () => {
    const valid = manifestFixture(36);
    const missingBackCameraOverride = valid.replace(
      /\s*<uses-feature android:name="android\.hardware\.camera"[^>]*\/>/u,
      '',
    );
    expect(() => {
      validateCapabilityManifest(
        missingBackCameraOverride,
        optionsFor(36),
        'missing-camera.xml',
      );
    }).toThrow(/android\.hardware\.camera/u);

    const requiredAutofocus = valid.replace(
      'android:name="android.hardware.camera.autofocus" android:required="false"',
      'android:name="android.hardware.camera.autofocus" android:required="true"',
    );
    expect(() => {
      validateCapabilityManifest(
        requiredAutofocus,
        optionsFor(36),
        'required-autofocus.xml',
      );
    }).toThrow(/android:required=false/u);

    const wrongServiceType = valid.replace(
      'android:foregroundServiceType="dataSync"',
      'android:foregroundServiceType="location"',
    );
    expect(() => {
      validateCapabilityManifest(
        wrongServiceType,
        optionsFor(36),
        'wrong-service.xml',
      );
    }).toThrow(/foregroundServiceType=dataSync/u);
  });

  it('binds local-network permission to the actual target profile', () => {
    expect(() => {
      validateCapabilityManifest(
        manifestFixture(37).replace(
          /\s*<uses-permission android:name="android\.permission\.ACCESS_LOCAL_NETWORK"[^>]*\/>/u,
          '',
        ),
        optionsFor(37),
        'api37-missing-permission.xml',
      );
    }).toThrow(/ACCESS_LOCAL_NETWORK/u);

    const pollutedBaseline = manifestFixture(36).replace(
      '  <application>',
      `  <uses-permission android:name="android.permission.ACCESS_LOCAL_NETWORK" />
  <application>`,
    );
    expect(() => {
      validateCapabilityManifest(
        pollutedBaseline,
        optionsFor(36),
        'baseline-extra-permission.xml',
      );
    }).toThrow(/数量应为 0/u);
  });

  it('does not accept attributes from a fake Android namespace', () => {
    const fakeNamespace = manifestFixture(37, true).replace(
      'xmlns:android="http://schemas.android.com/apk/res/android"',
      'xmlns:android="urn:not-android"',
    );

    expect(() => {
      validateCapabilityManifest(
        fakeNamespace,
        optionsFor(37, true),
        'fake-namespace.xml',
      );
    }).toThrow(/Android XML namespace/u);
  });
});
