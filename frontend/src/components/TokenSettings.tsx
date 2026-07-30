/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0 AND LicenseRef-DocRestore-Commercial
 *
 * This file contains material from the public DocRestore baseline at
 * 19ca6b1444758d076d5c3e66b78f68d0066a4694. Original portions remain under Apache-2.0.
 * DocRestore Pro modifications made after 2026-07-03 are proprietary.
 */

/**
 * API Token 配置弹窗
 *
 * 对应服务端环境变量 DOCRESTORE_API_TOKEN。
 * 设计参考 TaskForm 的 LLM Key localStorage 持久化模式。
 */

import { useState } from "react";

import { clearApiToken, loadApiToken, saveApiToken } from "../api/auth";
import { createApiToken, deleteApiToken } from "../api/client";
import type { TokenSource } from "../api/schemas";
import {
  fromUnknown,
  renderLocalized,
  useTranslation,
  type LocalizedError,
} from "../i18n";

interface TokenSettingsProps {
  readonly onClose: () => void;
  /** 服务是否要求 token（来自 /auth/info）；false=insecure 无需设置。 */
  readonly authRequired?: boolean | undefined;
  /** token 来源（来自 /auth/info），用于定制"如何获取"指引；缺省按 device_file。 */
  readonly tokenSource?: TokenSource | undefined;
  /** device token 文件真实路径（来自 /auth/info，仅 device_file/unknown 提供）；
   *  用于显示精确 cat 命令，缺省回退默认路径。 */
  readonly tokenFile?: string | undefined;
}

/** 遮蔽 token 显示：保留前 4 位和后 4 位 */
function maskToken(token: string): string {
  if (token.length <= 8) {
    return "*".repeat(token.length);
  }
  return `${token.slice(0, 4)}${"*".repeat(Math.min(token.length - 8, 8))}${token.slice(-4)}`;
}

export function TokenSettings(
  { onClose, authRequired, tokenSource, tokenFile }: TokenSettingsProps,
): React.JSX.Element {
  const { t } = useTranslation();
  const [current, setCurrent] = useState(loadApiToken);
  const [draft, setDraft] = useState("");
  const [operation, setOperation] = useState<"idle" | "create" | "delete">("idle");
  const [noticeKey, setNoticeKey] = useState<string | undefined>();
  const [error, setError] = useState<LocalizedError | undefined>();
  const hasSaved = current !== "";

  // 默认按 device_file（后端默认就是自动生成的 device token）给指引。
  const effectiveSource: TokenSource = tokenSource ?? "device_file";
  // device token 读取命令：优先用后端回传的真实路径（遵循 XDG / 平台约定，解决
  // 硬编码 ~/.config 在设了 XDG 或非 Linux 平台指错文件），缺省回退默认路径。
  // 整条一个字符串不断行，避免复制出错。
  const deviceTokenCmd = `cat ${tokenFile ?? "~/.config/docrestore/device_token"}`;
  const showInsecureNote = authRequired === false;
  const canManageDeviceToken = !showInsecureNote && effectiveSource === "device_file";
  const canCallManageApi = canManageDeviceToken && hasSaved;
  const isBusy = operation !== "idle";
  // 未保存且需要鉴权时才展示"如何获取"，引导用户先拿到 token 再粘贴。
  const showHowTo = !showInsecureNote && !hasSaved;

  const handleSave = (): void => {
    const trimmed = draft.trim();
    if (!trimmed) return;
    saveApiToken(trimmed);
    setCurrent(trimmed);
    setDraft("");
    setNoticeKey(undefined);
    setError(undefined);
  };

  const handleClear = (): void => {
    clearApiToken();
    setCurrent("");
    setNoticeKey(undefined);
    setError(undefined);
  };

  const handleCreateServerToken = async (): Promise<void> => {
    setOperation("create");
    setNoticeKey(undefined);
    setError(undefined);
    try {
      const result = await createApiToken();
      saveApiToken(result.token);
      setCurrent(result.token);
      setDraft("");
      setNoticeKey("tokenSettings.createSuccess");
    } catch (error_: unknown) {
      setError(fromUnknown(error_, "tokenSettings.operationFailed"));
    } finally {
      setOperation("idle");
    }
  };

  const handleDeleteServerToken = async (): Promise<void> => {
    if (!globalThis.confirm(t("tokenSettings.deleteConfirm"))) return;
    setOperation("delete");
    setNoticeKey(undefined);
    setError(undefined);
    try {
      await deleteApiToken();
      clearApiToken();
      setCurrent("");
      setDraft("");
      setNoticeKey("tokenSettings.deleteSuccess");
    } catch (error_: unknown) {
      setError(fromUnknown(error_, "tokenSettings.operationFailed"));
    } finally {
      setOperation("idle");
    }
  };

  return (
    <div
      className="modal-overlay"
      onClick={onClose}
      onKeyDown={(e) => {
        if (e.key === "Escape") onClose();
      }}
      role="button"
      tabIndex={0}
    >
      <div
        className="modal-content token-settings"
        onClick={(e) => { e.stopPropagation(); }}
        onKeyDown={(e) => { e.stopPropagation(); }}
        role="dialog"
        aria-label={t("tokenSettings.ariaLabel")}
      >
        <h2>{t("tokenSettings.title")}</h2>
        <p className="token-hint">
          {t("tokenSettings.hintPrefix")}<code>DOCRESTORE_API_TOKEN</code>
          {t("tokenSettings.hintSuffix")}
        </p>

        {showInsecureNote && (
          <p className="token-insecure-note">
            {t("tokenSettings.insecureNote")}
          </p>
        )}

        {showHowTo && (
          <div className="token-howto">
            <p className="token-howto-title">{t("tokenSettings.howToTitle")}</p>
            {/* env 是特例；device_file / unknown / 缺省都回退到 device 指引 */}
            {effectiveSource === "env" ? (
              <ol className="token-howto-steps">
                <li>
                  {t("tokenSettings.howToEnvStep1")}
                  <code>DOCRESTORE_API_TOKEN</code>
                  {t("tokenSettings.howToEnvStep1Suffix")}
                </li>
                <li>{t("tokenSettings.howToEnvStep2")}</li>
              </ol>
            ) : (
              <ol className="token-howto-steps">
                <li>{t("tokenSettings.howToDeviceStep1")}</li>
                <li>
                  {t("tokenSettings.howToDeviceStep2")}
                  <code className="token-howto-cmd">{deviceTokenCmd}</code>
                </li>
                <li>{t("tokenSettings.howToDeviceStep3")}</li>
              </ol>
            )}
            {effectiveSource !== "env" && (
              <p className="token-howto-note">
                {t("tokenSettings.howToDeviceNote")}
              </p>
            )}
          </div>
        )}

        {hasSaved ? (
          <div className="token-saved">
            <code className="token-mask">{maskToken(current)}</code>
            <button type="button" className="token-clear-btn" onClick={handleClear}>
              {t("common.clear")}
            </button>
          </div>
        ) : (
          <div className="token-input-row">
            <input
              type="password"
              value={draft}
              autoFocus
              onChange={(e) => { setDraft(e.target.value); }}
              onKeyDown={(e) => {
                if (e.key === "Enter") handleSave();
              }}
              placeholder={t("tokenSettings.placeholder")}
              className="token-input"
            />
            <button
              type="button"
              className="token-save-btn"
              onClick={handleSave}
              disabled={!draft.trim()}
            >
              {t("common.save")}
            </button>
          </div>
        )}

        {!showInsecureNote && (
          <div className="token-server-actions">
            {canManageDeviceToken ? (
              <>
                <p className="token-server-hint">
                  {hasSaved
                    ? t("tokenSettings.deviceManageHint")
                    : t("tokenSettings.manageNeedsSavedToken")}
                </p>
                <div className="token-server-buttons">
                  <button
                    type="button"
                    className="token-generate-btn"
                    onClick={() => { void handleCreateServerToken(); }}
                    disabled={isBusy || !canCallManageApi}
                  >
                    {operation === "create"
                      ? t("tokenSettings.generating")
                      : t("tokenSettings.generate")}
                  </button>
                  <button
                    type="button"
                    className="token-revoke-btn"
                    onClick={() => { void handleDeleteServerToken(); }}
                    disabled={isBusy || !canCallManageApi}
                  >
                    {operation === "delete"
                      ? t("tokenSettings.revoking")
                      : t("tokenSettings.revoke")}
                  </button>
                </div>
              </>
            ) : (
              <p className="token-managed-note">
                {effectiveSource === "env"
                  ? t("tokenSettings.envManagedNote")
                  : t("tokenSettings.unmanagedNote")}
              </p>
            )}
          </div>
        )}

        {noticeKey !== undefined && (
          <p className="token-operation-ok">{t(noticeKey)}</p>
        )}
        {error !== undefined && (
          <p className="token-operation-error">{renderLocalized(error, t)}</p>
        )}

        <button type="button" className="modal-close-btn" onClick={onClose}>
          {t("common.close")}
        </button>
      </div>
    </div>
  );
}
