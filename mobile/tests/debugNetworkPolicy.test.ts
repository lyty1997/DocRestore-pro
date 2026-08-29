// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, join, resolve } from 'node:path';
import { env } from 'node:process';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';
import { z } from 'zod';

const mobileRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const require = createRequire(import.meta.url);

interface ExpoUrlCreator {
  constructDevClientUrl(): string | null;
  constructUrl(): string;
}

type ExpoUrlCreatorConstructor = new (
    defaults: {
      readonly hostType?: 'lan' | 'localhost' | 'tunnel';
      readonly scheme: string;
    },
    bundlerInfo: {
      readonly port: number;
      readonly getTunnelUrl: () => null;
    },
    gatewayInfo: { readonly address: string },
  ) => ExpoUrlCreator;

type XmlPolicyCheck = (source: string, path: string) => void;
type ResolveHostType = (options: {
  readonly host?: string;
  readonly offline?: boolean;
  readonly lan?: boolean;
  readonly localhost?: boolean;
  readonly tunnel?: boolean;
}) => 'lan' | 'localhost' | 'tunnel';

const policySchema = z.object({
  DEBUG_CLEARTEXT_DOMAINS: z.array(z.string()).readonly(),
});
const expoCliSchema = z.object({
  UrlCreator: z.custom<ExpoUrlCreatorConstructor>(
    (value) => typeof value === 'function',
  ),
});
const expoResolveOptionsSchema = z.object({
  resolveHostType: z.custom<ResolveHostType>(
    (value) => typeof value === 'function',
  ),
});
const packageJsonSchema = z.object({
  scripts: z.object({
    start: z.string(),
    android: z.string(),
  }),
});
const prebuildPolicySchema = z.object({
  requireExactDebugNetworkConfig: z.custom<XmlPolicyCheck>(
    (value) => typeof value === 'function',
  ),
  requireNoApplicationAttribute: z.custom<
    (source: string, name: string, path: string) => void
  >((value) => typeof value === 'function'),
  requireNoOverlayApplicationAttribute: z.custom<
    (source: string, name: string, path: string) => void
  >((value) => typeof value === 'function'),
});

const validNetworkConfig = `<?xml version="1.0" encoding="utf-8"?>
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

describe('restricted Android debug network policy', () => {
  it('locks the default start command to the Expo localhost mode', () => {
    const packageJsonSource: unknown = JSON.parse(
      readFileSync(join(mobileRoot, 'package.json'), 'utf8'),
    );
    const packageJson = packageJsonSchema.parse(packageJsonSource);
    const resolveOptionsModule: unknown = require(
      join(
        mobileRoot,
        'node_modules',
        'expo',
        'node_modules',
        '@expo',
        'cli',
        'build',
        'src',
        'start',
        'resolveOptions.js',
      ),
    );
    const { resolveHostType } =
      expoResolveOptionsSchema.parse(resolveOptionsModule);

    expect(packageJson.scripts.start).toBe(
      'expo start --dev-client --localhost',
    );
    expect(resolveHostType({})).toBe('lan');
    expect(resolveHostType({ localhost: true })).toBe('localhost');
  });

  it('reuses a loopback Metro server without starting the LAN bundler', () => {
    const packageJsonSource: unknown = JSON.parse(
      readFileSync(join(mobileRoot, 'package.json'), 'utf8'),
    );
    const packageJson = packageJsonSchema.parse(packageJsonSource);
    const expoCliModule: unknown = require(
      join(
        mobileRoot,
        'node_modules',
        'expo',
        'node_modules',
        '@expo',
        'cli',
        'build',
        'src',
        'start',
        'server',
        'UrlCreator.js',
      ),
    );
    const { UrlCreator } = expoCliSchema.parse(expoCliModule);
    const rawPreviousPackagerHostname: unknown =
      env['REACT_NATIVE_PACKAGER_HOSTNAME'];
    const previousPackagerHostname = z
      .string()
      .optional()
      .parse(rawPreviousPackagerHostname);

    try {
      delete env['REACT_NATIVE_PACKAGER_HOSTNAME'];
      const lanCreator = new UrlCreator(
        { scheme: 'docrestore' },
        { port: 8081, getTunnelUrl: () => null },
        { address: '192.0.2.1' },
      );
      const lanDevClientUrl = lanCreator.constructDevClientUrl();
      const lanManifestUrl = new URL(
        lanDevClientUrl ?? '',
      ).searchParams.get('url');

      env['REACT_NATIVE_PACKAGER_HOSTNAME'] = '127.0.0.1';
      const loopbackCreator = new UrlCreator(
        { scheme: 'docrestore' },
        { port: 8081, getTunnelUrl: () => null },
        { address: '192.0.2.1' },
      );
      const loopbackDevClientUrl = loopbackCreator.constructDevClientUrl();
      const loopbackManifestUrl = new URL(
        loopbackDevClientUrl ?? '',
      ).searchParams.get('url');

      expect(packageJson.scripts.android).toBe(
        'cross-env REACT_NATIVE_PACKAGER_HOSTNAME=127.0.0.1 expo run:android --no-bundler',
      );
      expect(new URL(lanManifestUrl ?? '').hostname).toBe('192.0.2.1');
      expect(new URL(loopbackManifestUrl ?? '').hostname).toBe('127.0.0.1');
    } finally {
      if (previousPackagerHostname === undefined) {
        delete env['REACT_NATIVE_PACKAGER_HOSTNAME'];
      } else {
        env['REACT_NATIVE_PACKAGER_HOSTNAME'] = previousPackagerHostname;
      }
    }
  });

  it('covers the actual Expo localhost development-client hostname', () => {
    const policyModule: unknown = require(
      join(mobileRoot, 'plugins', 'restrictedDebugNetworkPolicy.cjs'),
    );
    const expoCliModule: unknown = require(
      join(
        mobileRoot,
        'node_modules',
        'expo',
        'node_modules',
        '@expo',
        'cli',
        'build',
        'src',
        'start',
        'server',
        'UrlCreator.js',
      ),
    );
    const policy = policySchema.parse(policyModule);
    const { UrlCreator } = expoCliSchema.parse(expoCliModule);
    const creator = new UrlCreator(
      { hostType: 'localhost', scheme: 'docrestore' },
      { port: 8081, getTunnelUrl: () => null },
      { address: '192.0.2.1' },
    );

    const manifestUrl = creator.constructUrl();
    const devClientUrl = creator.constructDevClientUrl();

    expect(policy.DEBUG_CLEARTEXT_DOMAINS).toEqual([
      'localhost',
      '127.0.0.1',
    ]);
    expect(new URL(manifestUrl).hostname).toBe('127.0.0.1');
    expect(devClientUrl).not.toBeNull();
    const embeddedManifestUrl = new URL(devClientUrl ?? '').searchParams.get(
      'url',
    );
    expect(embeddedManifestUrl).not.toBeNull();
    expect(new URL(embeddedManifestUrl ?? '').hostname).toBe('127.0.0.1');
    expect(policy.DEBUG_CLEARTEXT_DOMAINS).toContain(
      new URL(manifestUrl).hostname,
    );
  });

  it('binds both loopback domains to the sole cleartext opt-in', () => {
    const validatorModule: unknown = require(
      join(mobileRoot, 'scripts', 'prebuildSecurityPolicy.cjs'),
    );
    const { requireExactDebugNetworkConfig } = prebuildPolicySchema.parse(
      validatorModule,
    );

    expect(() => {
      requireExactDebugNetworkConfig(validNetworkConfig, 'valid.xml');
    }).not.toThrow();

    const splitPolicy = validNetworkConfig.replace(
      '        <domain includeSubdomains="false">127.0.0.1</domain>',
      `    </domain-config>
    <domain-config cleartextTrafficPermitted="false">
        <domain includeSubdomains="false">127.0.0.1</domain>`,
    );
    expect(() => {
      requireExactDebugNetworkConfig(splitPolicy, 'split.xml');
    }).toThrow(/不符合精确 debug Network Security Config 基线/u);

    const commentedOnlyPolicy = validNetworkConfig.replace(
      /<network-security-config>[\s\S]*<\/network-security-config>/u,
      `<network-security-config>
  <!--
    <base-config cleartextTrafficPermitted="false" />
    <domain-config cleartextTrafficPermitted="true">
      <domain includeSubdomains="false">localhost</domain>
      <domain includeSubdomains="false">127.0.0.1</domain>
    </domain-config>
  -->
</network-security-config>`,
    );
    expect(() => {
      requireExactDebugNetworkConfig(commentedOnlyPolicy, 'commented.xml');
    }).toThrow(/不符合精确 debug Network Security Config 基线/u);
  });

  it('parses manifest attributes instead of relying on exact substrings', () => {
    const validatorModule: unknown = require(
      join(mobileRoot, 'scripts', 'prebuildSecurityPolicy.cjs'),
    );
    const { requireNoApplicationAttribute } = prebuildPolicySchema.parse(
      validatorModule,
    );
    const formattedManifest = `<manifest>
  <application android:networkSecurityConfig = '@xml/debug_policy' />
</manifest>`;

    expect(() => {
      requireNoApplicationAttribute(
        formattedManifest,
        'android:networkSecurityConfig',
        'AndroidManifest.xml',
      );
    }).toThrow(/不得声明 android:networkSecurityConfig/u);

    const aliasedManifest = `<manifest xmlns:a="http://schemas.android.com/apk/res/android">
  <application a:networkSecurityConfig="@xml/debug_policy" />
</manifest>`;
    expect(() => {
      requireNoApplicationAttribute(
        aliasedManifest,
        'android:networkSecurityConfig',
        'AndroidManifest.xml',
      );
    }).toThrow(/不得声明 android:networkSecurityConfig/u);

    const unicodeAliasManifest = `<manifest xmlns:本地="http://schemas.android.com/apk/res/android">
  <application 本地:networkSecurityConfig="@xml/debug_policy" />
</manifest>`;
    expect(() => {
      requireNoApplicationAttribute(
        unicodeAliasManifest,
        'android:networkSecurityConfig',
        'AndroidManifest.xml',
      );
    }).toThrow(/不得声明 android:networkSecurityConfig/u);
  });

  it('allows a release overlay without an application element', () => {
    const validatorModule: unknown = require(
      join(mobileRoot, 'scripts', 'prebuildSecurityPolicy.cjs'),
    );
    const { requireNoOverlayApplicationAttribute } =
      prebuildPolicySchema.parse(validatorModule);

    expect(() => {
      requireNoOverlayApplicationAttribute(
        '<manifest><uses-permission android:name="example" /></manifest>',
        'android:networkSecurityConfig',
        'release/AndroidManifest.xml',
      );
    }).not.toThrow();
  });
});
