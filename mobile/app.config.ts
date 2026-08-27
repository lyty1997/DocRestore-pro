// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

import { env } from 'node:process';

import type { ConfigContext, ExpoConfig } from 'expo/config';
import { z } from 'zod';

const androidProfileNameSchema = z.enum(['baseline', 'api37-probe']);

export type AndroidProfileName = z.infer<typeof androidProfileNameSchema>;

export interface AndroidProfile {
  readonly name: AndroidProfileName;
  readonly compileSdk: 36 | 37;
  readonly targetSdk: 36 | 37;
  readonly buildTools: '36.0.0' | '37.0.0';
  readonly additionalPermissions: readonly string[];
}

const BASELINE_PROFILE: AndroidProfile = {
  name: 'baseline',
  compileSdk: 36,
  targetSdk: 36,
  buildTools: '36.0.0',
  additionalPermissions: [],
};

const API37_PROBE_PROFILE: AndroidProfile = {
  name: 'api37-probe',
  compileSdk: 37,
  targetSdk: 37,
  buildTools: '37.0.0',
  additionalPermissions: ['android.permission.ACCESS_LOCAL_NETWORK'],
};

export function resolveAndroidProfile(
  rawProfile: unknown,
): AndroidProfile {
  const parsed = androidProfileNameSchema.safeParse(
    rawProfile === undefined ? 'baseline' : rawProfile,
  );
  if (!parsed.success) {
    throw new Error(
      'DOCRESTORE_ANDROID_PROFILE 只允许 baseline 或 api37-probe',
    );
  }

  return parsed.data === 'api37-probe'
    ? API37_PROBE_PROFILE
    : BASELINE_PROFILE;
}

export function createExpoConfig(_context: ConfigContext): ExpoConfig {
  const rawProfile: unknown = env['DOCRESTORE_ANDROID_PROFILE'];
  const profile = resolveAndroidProfile(rawProfile);

  return buildExpoConfig(profile);
}

export function buildExpoConfig(profile: AndroidProfile): ExpoConfig {

  const permissions = [
    'android.permission.CAMERA',
    'android.permission.INTERNET',
    'android.permission.ACCESS_NETWORK_STATE',
    'android.permission.ACCESS_WIFI_STATE',
    'android.permission.CHANGE_WIFI_MULTICAST_STATE',
    'android.permission.POST_NOTIFICATIONS',
    'android.permission.FOREGROUND_SERVICE',
    'android.permission.FOREGROUND_SERVICE_DATA_SYNC',
    ...profile.additionalPermissions,
  ];

  return {
    name: 'DocRestore',
    slug: 'docrestore-android',
    version: '0.1.0',
    platforms: ['android'],
    orientation: 'portrait',
    updates: {
      enabled: false,
    },
    android: {
      package: 'com.docrestore.mobile',
      versionCode: 1,
      allowBackup: false,
      permissions,
      blockedPermissions: [
        'android.permission.READ_EXTERNAL_STORAGE',
        'android.permission.WRITE_EXTERNAL_STORAGE',
        'android.permission.READ_MEDIA_IMAGES',
      ],
    },
    plugins: [
      'expo-dev-client',
      [
        'expo-build-properties',
        {
          android: {
            minSdkVersion: 29,
            compileSdkVersion: profile.compileSdk,
            targetSdkVersion: profile.targetSdk,
            buildToolsVersion: profile.buildTools,
            usesCleartextTraffic: false,
          },
        },
      ],
      './plugins/withRestrictedDebugNetwork.cjs',
      './plugins/withPinnedGradleWrapper.cjs',
    ],
    extra: {
      androidProbeProfile: profile.name,
    },
  };
}

export default createExpoConfig;
