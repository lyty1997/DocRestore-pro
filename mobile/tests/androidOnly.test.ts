// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

import {
  existsSync,
  readFileSync,
  readdirSync,
  type Dirent,
} from 'node:fs';
import { dirname, extname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

import { describe, expect, it } from 'vitest';
import { z } from 'zod';

const mobileRoot = resolve(dirname(fileURLToPath(import.meta.url)), '..');

const packageSchema = z.object({
  private: z.literal(true),
  license: z.literal('UNLICENSED'),
  scripts: z.record(z.string(), z.string()),
});

const moduleConfigSchema = z
  .object({
    platforms: z.tuple([z.literal('android')]),
    android: z.object({
      modules: z.array(z.string()).min(1),
    }),
  })
  .strict();

function sourceFiles(root: string): string[] {
  const entries: Dirent[] = readdirSync(root, { withFileTypes: true });
  return entries.flatMap((entry): string[] => {
    const path = join(root, entry.name);
    if (entry.isDirectory()) {
      return sourceFiles(path);
    }
    return ['.kt', '.ts', '.tsx'].includes(extname(entry.name)) ? [path] : [];
  });
}

describe('Android-only engineering gate', () => {
  it('has no iOS target or script', () => {
    const packageJson: unknown = JSON.parse(
      readFileSync(join(mobileRoot, 'package.json'), 'utf8'),
    );
    const parsedPackage = packageSchema.parse(packageJson);
    const moduleConfig: unknown = JSON.parse(
      readFileSync(
        join(
          mobileRoot,
          'modules/docrestore-platform/expo-module.config.json',
        ),
        'utf8',
      ),
    );

    expect(existsSync(join(mobileRoot, 'ios'))).toBe(false);
    expect(existsSync(join(mobileRoot, 'modules/docrestore-platform/ios'))).toBe(
      false,
    );
    expect(Object.keys(parsedPackage.scripts)).not.toContain('ios');
    expect(moduleConfigSchema.parse(moduleConfig).platforms).toEqual([
      'android',
    ]);
  });

  it('does not introduce a second business transport or permissive TLS', () => {
    const roots = [
      join(mobileRoot, 'App.tsx'),
      join(mobileRoot, 'app.config.ts'),
      join(mobileRoot, 'modules/docrestore-platform'),
    ];
    const files = roots.flatMap((root): string[] =>
      extname(root) === '' ? sourceFiles(root) : [root],
    );
    const combined = files
      .map((path) => readFileSync(path, 'utf8'))
      .join('\n');

    expect(combined).not.toMatch(/\bfetch\s*\(/u);
    expect(combined).not.toContain('OkHttpClient');
    expect(combined).not.toContain('bindProcessToNetwork');
    expect(combined).not.toMatch(/HostnameVerifier\s*\{\s*true\s*\}/u);
  });
});
