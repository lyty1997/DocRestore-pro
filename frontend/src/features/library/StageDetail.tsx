/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useRef, useState } from "react";

import {
  canKeepPage, downloadAsset, newKey, operation, readStage, type Group, type Preview,
} from "../../api/library";
import type { Admission } from "../../api/revisions";
import { useTranslation } from "../../i18n";
import { issues } from "./issues";
import { AdmissionForm } from "./AdmissionForm";
import { DAY_MS, nextCheck, now, onResume, remainingMs, until, type Instant } from "./stageTime";
import { useReadingError } from "./useReadingError";

export type StageDecision = Admission | (Pick<Admission, "item" | "key"> & { readonly discard: true });

interface Props {
  readonly id: string;
  readonly libraryId: string;
  readonly removing: readonly string[];
  readonly submit: (decision: StageDecision) => void;
  readonly onAction: () => void;
  readonly awaitingReceipt: boolean;
  readonly download: (stage: string) => Promise<void>;
  readonly changed: (target: Group, message: string, stage?: string) => void;
}

function Draft({ item }: { readonly item: Preview }): React.JSX.Element {
  const { t } = useTranslation();
  const report = useReadingError();
  const notes = issues(item, t);
  const [failure, setFailure] = useState<string>();
  const [ordinal, setOrdinal] = useState(0);
  const unit = item.units[ordinal];
  return (
    <div className="lib-stack">
      {item.state === "isolated" ? (
        <p className="lib-warning">{t("library.incomplete")}</p>
      ) : (
        <div className="lib-meta">
          <span>{t(item.decision.policy.local_only ? "library.localOnly" : "library.local")}</span>
          <span>{t("library." + item.decision.check)}</span>
          {item.decision.private_task && <span>{t("library.privateTask")}</span>}
          <span>{t("library.precision")} · {t("library." + (unit?.evidence?.precision ?? "text"))}</span>
        </div>
      )}
      {notes.length > 0 && (
        <details open className="lib-warning">
          <summary>{t("library.warnings")} · {notes.length}</summary>
          <ul>{notes.map((note) => <li key={note}>{note}</li>)}</ul>
        </details>
      )}
      {item.units.length > 1 && (
        <select value={ordinal} aria-label={t("library.body")} onChange={(event) => {
          setOrdinal(Number(event.target.value));
        }}>
          {item.units.map((row) => (
            <option key={row.ordinal} value={row.ordinal}>{row.name}</option>
          ))}
        </select>
      )}
      <pre className="lib-text" tabIndex={0}>{unit?.text}</pre>
      {unit?.assets.map((asset) => (
        <div className="lib-row lib-asset" key={asset.ref.id}>
          <span>{t("library." + asset.ref.role)} · {asset.name}</span>
          <small>{asset.ref.size.toLocaleString()} B</small>
          {asset.retainable && (
            <button type="button" onClick={() => {
              setFailure(undefined);
              void downloadAsset(item.stage_id, asset.ref.id).catch((error: unknown) => {
                setFailure(report(error));
              });
            }}>{t("library.download")}</button>
          )}
        </div>
      ))}
      {failure !== undefined && <p role="alert">{t("library.error", { reason: failure })}</p>}
    </div>
  );
}

export function StageDetail({
  id, libraryId, removing, submit, onAction, awaitingReceipt, changed, download,
}: Props): React.JSX.Element {
  const { t, language } = useTranslation();
  const report = useReadingError();
  const [item, setItem] = useState<Preview>();
  const [error, setError] = useState<string>();
  const [refreshError, setRefreshError] = useState<string>();
  const [confirm, setConfirm] = useState(false);
  const [review, setReview] = useState(false);
  const [working, setWorking] = useState(false);
  const mounted = useRef(false);
  const exporting = useRef(false);
  const expires = useRef<Instant>({ wall: 0, monotonic: 0 });
  useEffect(() => {
    mounted.current = true;
    let closed = false;
    const requested = now();
    void readStage(id).then((data) => {
      if (closed) return;
      expires.current = until(requested, data.remaining_seconds * 1000);
      if (remainingMs(expires.current, now()) <= 0) setError("STAGE_EXPIRED");
      else setItem(data);
    }).catch((error_: unknown) => {
      if (!closed) setError(report(error_));
    });
    return () => { closed = true; mounted.current = false; };
  }, [id, report]);

  useEffect(() => {
    if (item === undefined) return;
    let closed = false;
    // 保留首次获取时计算的截止时间。切换语言或提醒状态时不能重新起算。
    let deadline: number | undefined;
    const schedule = (): boolean => {
      globalThis.clearTimeout(deadline);
      if (closed) return false;
      const current = now();
      const remaining = remainingMs(expires.current, current);
      if (remaining <= 0) {
        closed = true;
        changed("cleanup", t("library.expired"));
        return false;
      }
      // 休眠或校时后，将较短的剩余时间同时用于两种时钟。
      expires.current = until(current, remaining);
      if (!item.expiring && remaining <= DAY_MS) setItem({ ...item, expiring: true });
      deadline = globalThis.setTimeout(schedule, nextCheck(remaining));
      return true;
    };
    const refresh = (): void => {
      if (!schedule()) return;
      const requested = now();
      void operation(item.operation_id).then((view) => {
        if (closed) return;
        setRefreshError(undefined);
        if (view.can_preview === false) {
          changed(item.state, t("library.refreshNeeded"));
          return;
        }
        if (view.remaining_seconds !== undefined) {
          const limit = until(requested, view.remaining_seconds * 1000);
          expires.current = {
            wall: Math.min(expires.current.wall, limit.wall),
            monotonic: Math.min(expires.current.monotonic, limit.monotonic),
          };
          if (!schedule()) return;
        }
        if (view.state === "exported" && exporting.current) return;
        if (view.state === "expired") changed("cleanup", t("library.expired"));
        // 操作终态不含版本或正式来源 ID。撤下预览，回执由工作台按原请求取回。
        else if (view.state === "admitted") changed(item.state, "");
        else if (view.state === "exported" && item.state !== "exported" && view.stage_id === id) {
          changed("exported", t("library.refreshNeeded"), id);
        } else if (view.state_version !== item.state_version) {
          changed("pending", t("library.refreshNeeded"));
        } else if (view.expiring && !item.expiring) {
          setItem({ ...item, expiring: view.expiring,
            remaining_seconds: view.remaining_seconds ?? item.remaining_seconds });
        }
      }).catch((error_: unknown) => {
        if (closed) return;
        if (canKeepPage(error_)) setRefreshError(report(error_));
        else { setItem(undefined); setError(report(error_)); }
      });
    };
    schedule();
    const timer = globalThis.setInterval(refresh, 30_000);
    const stop = onResume(refresh);
    return () => {
      closed = true;
      globalThis.clearInterval(timer);
      globalThis.clearTimeout(deadline);
      stop();
    };
  }, [changed, id, item, report, t]);

  async function exportDraft(): Promise<void> {
    if (working) return;
    setWorking(true);
    setError(undefined);
    try {
      exporting.current = true;
      await download(id);
      if (mounted.current) changed("exported", t("library.downloaded"), id);
    } catch (error_: unknown) {
      if (mounted.current) {
        const code = report(error_);
        if (code === "STAGE_EXPIRED") changed("cleanup", t("library.expired"));
        else setError(code);
      }
    } finally {
      exporting.current = false;
      setWorking(false);
    }
  }
  return (
    <article className="lib-card lib-detail lib-stack">
      {error !== undefined && <p role="alert">{t("library.error", { reason: error })}</p>}
      {refreshError !== undefined && <p role="alert">{t("library.error", { reason: refreshError })}</p>}
      {item === undefined && !error && <p role="status">{t("common.loading")}</p>}
      {item !== undefined && (
        <>
          <header>
            <div className="lib-row">
              <small>{item.format.toUpperCase()} · {t("library.version", { id: item.snapshot.slice(0, 10) })}</small>
              {item.expiring && <span className="lib-soon">{t("library.soon")}</span>}
            </div>
            <h2>{item.name ?? t("library.isolatedItem")}</h2>
            <div className="lib-meta">
              <span>{t("library.published", { when: new Date(item.published_at).toLocaleString(language) })}</span>
              <span>{t("library.expires", { when: new Date(item.expires_at).toLocaleString(language) })}</span>
            </div>
          </header>
          <Draft item={item} />
          {!review && item.state !== "isolated" && <p className="lib-note">{t("library.exportHint")}</p>}
          {!awaitingReceipt && (review && item.state !== "isolated" ? (
            <AdmissionForm item={item} libraryId={libraryId} removing={removing} submit={submit}
              cancel={() => { setReview(false); }} />
          ) : <div className="lib-row lib-actions" onClickCapture={onAction}>
            {confirm ? (
              <>
                <strong>{t("library.discardAsk")}</strong>
                <button type="button" onClick={() => { setConfirm(false); }}>{t("common.cancel")}</button>
                <button type="button" className="lib-remove" disabled={working}
                  onClick={() => {
                    submit({ discard: true, key: newKey(), item: { stage_id: id, operation_id: item.operation_id } });
                  }}>{t("common.confirm")}</button>
              </>
            ) : (
              <>
                <button type="button" className="lib-remove" disabled={working}
                  onClick={() => { setConfirm(true); }}>{t("library.discard")}</button>
                {item.state !== "isolated" && (
                  <div className="lib-row">
                    <button type="button" disabled={working}
                      onClick={() => { void exportDraft(); }}>{t("library.export")}</button>
                    <button type="button" disabled={working} className="lib-primary"
                      onClick={() => { setReview(true); }}>{t("library.import")}</button>
                  </div>
                )}
              </>
            )}
          </div>)}
        </>
      )}
    </article>
  );
}
