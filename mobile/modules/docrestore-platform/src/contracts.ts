// SPDX-FileCopyrightText: 2026 lyty1997
// SPDX-License-Identifier: LicenseRef-DocRestore-Commercial

import { z } from 'zod';

export const platformCapabilitySchema = z.enum([
  'camera',
  'media_store',
  'no_backup_storage',
  'keystore_aes',
  'keystore_device_key',
  'nsd',
  'qr_decode',
  'tls13_mtls',
  'wifi_network',
  'notifications',
  'work_manager',
  'foreground_service',
]);

export type PlatformCapability = z.infer<typeof platformCapabilitySchema>;

export const probeStatusSchema = z.enum([
  'supported',
  'needs_permission',
  'manual_required',
  'blocked',
  'unsupported',
  'failed',
]);

export const probeCodeSchema = z.enum([
  'ok',
  'feature_absent',
  'permission_required',
  'api_unavailable',
  'no_wifi_network',
  'operation_rejected',
  'manual_transition_required',
  'dependency_not_ready',
  'timeout',
  'cleanup_failed',
  'internal_error',
]);

export const probeCleanupSchema = z.enum([
  'not_applicable',
  'complete',
  'failed',
]);

export const probeResultSchema = z
  .object({
    schemaVersion: z.literal(1),
    capability: platformCapabilitySchema,
    status: probeStatusSchema,
    code: probeCodeSchema,
    apiLevel: z.number().int().nonnegative(),
    targetSdk: z.number().int().positive(),
    cleanup: probeCleanupSchema,
  })
  .strict()
  .superRefine((result, context) => {
    if ((result.status === 'supported') !== (result.code === 'ok')) {
      context.addIssue({
        code: 'custom',
        message: 'supported 与 ok 必须同时出现',
      });
    }
    if (
      (result.cleanup === 'failed') !==
      (result.status === 'failed' && result.code === 'cleanup_failed')
    ) {
      context.addIssue({
        code: 'custom',
        message: '清理失败必须使用 failed/cleanup_failed',
      });
    }
  });

export type ProbeResult = z.infer<typeof probeResultSchema>;

export const probeEnvironmentSchema = z
  .object({
    schemaVersion: z.literal(1),
    apiLevel: z.number().int().nonnegative(),
    targetSdk: z.number().int().positive(),
    deviceKind: z.enum(['physical', 'emulator']),
  })
  .strict();

export type ProbeEnvironment = z.infer<typeof probeEnvironmentSchema>;
