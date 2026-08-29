// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

const { readFileSync, writeFileSync } = require('node:fs');
const { join } = require('node:path');

const { withDangerousMod } = require('@expo/config-plugins');

const DISTRIBUTION_URL =
  'distributionUrl=https\\://services.gradle.org/distributions/gradle-9.3.1-bin.zip';
const DISTRIBUTION_SHA256 =
  'b266d5ff6b90eada6dc3b20cb090e3731302e553a27c5d3e4df1f0d76beaff06';
const NETWORK_TIMEOUT_MILLIS = 120_000;

function withPinnedGradleWrapper(config) {
  return withDangerousMod(config, [
    'android',
    (modConfig) => {
      const propertiesPath = join(
        modConfig.modRequest.platformProjectRoot,
        'gradle',
        'wrapper',
        'gradle-wrapper.properties',
      );
      const source = readFileSync(propertiesPath, 'utf8');
      if (!source.includes(DISTRIBUTION_URL)) {
        throw new Error('Expo Gradle wrapper 版本已变化，必须重新审核 distribution');
      }

      const shaProperty = `distributionSha256Sum=${DISTRIBUTION_SHA256}`;
      const existingSha = source.match(/^distributionSha256Sum=(.+)$/mu)?.[1];
      if (existingSha !== undefined && existingSha !== DISTRIBUTION_SHA256) {
        throw new Error('Expo Gradle wrapper SHA-256 与冻结值不一致');
      }

      let updated = source.replace(
        /^networkTimeout=\d+$/mu,
        `networkTimeout=${NETWORK_TIMEOUT_MILLIS}`,
      );
      if (!updated.includes(shaProperty)) {
        updated = updated.replace(
          `${DISTRIBUTION_URL}\n`,
          `${DISTRIBUTION_URL}\n${shaProperty}\n`,
        );
      }
      writeFileSync(propertiesPath, updated, 'utf8');
      return modConfig;
    },
  ]);
}

module.exports = withPinnedGradleWrapper;
