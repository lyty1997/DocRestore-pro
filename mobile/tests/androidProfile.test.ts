// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

import { describe, expect, it } from 'vitest';

import { buildExpoConfig, resolveAndroidProfile } from '../app.config';

describe('Android build profile', () => {
  it('defaults to the Expo-supported API 36 baseline', () => {
    const profile = resolveAndroidProfile(undefined);

    expect(profile).toMatchObject({
      name: 'baseline',
      compileSdk: 36,
      targetSdk: 36,
      buildTools: '36.0.0',
      additionalPermissions: [],
    });
    const config = buildExpoConfig(profile);
    expect(config.platforms).toEqual(['android']);
    expect(config.updates?.enabled).toBe(false);
    expect(config.android?.allowBackup).toBe(false);
    expect(config.android?.blockedPermissions).toEqual(
      expect.arrayContaining([
        'android.permission.READ_EXTERNAL_STORAGE',
        'android.permission.WRITE_EXTERNAL_STORAGE',
        'android.permission.READ_MEDIA_IMAGES',
      ]),
    );
    expect(JSON.stringify(config.plugins)).toContain(
      './plugins/withRestrictedDebugNetwork.cjs',
    );
    expect(JSON.stringify(config.plugins)).toContain(
      './plugins/withPinnedGradleWrapper.cjs',
    );
  });

  it('isolates Android 17 local-network permission in the API 37 probe', () => {
    const profile = resolveAndroidProfile('api37-probe');
    const config = buildExpoConfig(profile);

    expect(profile.targetSdk).toBe(37);
    expect(config.android?.permissions).toContain(
      'android.permission.ACCESS_LOCAL_NETWORK',
    );
  });

  it('fails loudly for an unknown build profile', () => {
    expect(() => resolveAndroidProfile('release-ish')).toThrow(
      'DOCRESTORE_ANDROID_PROFILE',
    );
  });
});
