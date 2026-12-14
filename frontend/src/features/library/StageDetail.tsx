/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useRef, useState } from "react";

import {
  discard, downloadAsset, exportStage, operation, readStage, reason, type Group, type Preview,
} from "../../api/library";
import type { Receipt } from "../../api/revisions";
import { useTranslation } from "../../i18n";
import { issues } from "./issues";
import { AdmissionForm } from "./AdmissionForm";

interface Props {
  readonly id: string;
  readonly libraryId: string;
  readonly admitted: (receipt: Receipt) => void;
  readonly changed: (target: Group, message: string, stage?: string) => void;
}

function Draft({ item }: { readonly item: Preview }): React.JSX.Element {
  const { t } = useTranslation();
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
                setFailure(reason(error));
              });
            }}>{t("library.download")}</button>
          )}
        </div>
      ))}
      {failure !== undefined && <p role="alert">{t("library.error", { reason: failure })}</p>}
    </div>
  );
}

export function StageDetail({ id, libraryId, admitted, changed }: Props): React.JSX.Element {
  const { t, language } = useTranslation();
  const [item, setItem] = useState<Preview>();
  const [error, setError] = useState<string>();
  const [confirm, setConfirm] = useState(false);
  const [review, setReview] = useState(false);
  const [working, setWorking] = useState(false);
  const mounted = useRef(false);
  useEffect(() => {
    mounted.current = true;
    let closed = false;
    void readStage(id).then((data) => {
      if (!closed) setItem(data);
    }).catch((error_: unknown) => {
      if (!closed) setError(reason(error_));
    });
    return () => { closed = true; mounted.current = false; };
  }, [id]);

  useEffect(() => {
    if (item === undefined) return;
    let closed = false;
    const expire = (): void => {
      if (!closed) changed("cleanup", t("library.expired"));
    };
    const refresh = (): void => {
      void operation(item.operation_id).then((view) => {
        if (closed) return;
        if (view.state === "expired") expire();
        else if (view.state_version !== item.state_version) {
          changed("pending", t("library.refreshNeeded"));
        } else if (view.expiring !== undefined && view.expiring !== item.expiring) {
          setItem({ ...item, expiring: view.expiring,
            remaining_seconds: view.remaining_seconds ?? item.remaining_seconds });
        }
      }).catch((error_: unknown) => {
        if (!closed) { setItem(undefined); setError(reason(error_)); }
      });
    };
    const timer = globalThis.setInterval(refresh, 30_000);
    // 浏览器计时器最大间隔比默认 30 天短。长时段由服务器重查。
    const deadline = item.remaining_seconds < 2_000_000
      ? globalThis.setTimeout(expire, item.remaining_seconds * 1000) : undefined;
    globalThis.addEventListener("focus", refresh);
    return () => {
      closed = true;
      globalThis.clearInterval(timer);
      globalThis.clearTimeout(deadline);
      globalThis.removeEventListener("focus", refresh);
    };
  }, [changed, item, t]);

  async function resolve(remove: boolean): Promise<void> {
    if (working) return;
    setWorking(true);
    setError(undefined);
    try {
      if (remove) {
        const result = await discard(id);
        if (!mounted.current) return;
        if (result.state === "discarding") changed("cleanup", t("library.cleanupHint"));
        else changed("pending", t("library.discarded"));
      } else {
        await exportStage(id);
        if (mounted.current) changed("exported", t("library.downloaded"), id);
      }
    } catch (error_: unknown) {
      if (mounted.current) {
        const code = reason(error_);
        if (code === "STAGE_EXPIRED") changed("cleanup", t("library.expired"));
        else setError(code);
      }
    } finally {
      setWorking(false);
    }
  }
  return (
    <article className="lib-card lib-detail lib-stack">
      {error !== undefined && <p role="alert">{t("library.error", { reason: error })}</p>}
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
          {review && item.state !== "isolated" ? (
            <AdmissionForm item={item} libraryId={libraryId} admitted={admitted}
              cancel={() => { setReview(false); }} />
          ) : <div className="lib-row lib-actions">
            {confirm ? (
              <>
                <strong>{t("library.discardAsk")}</strong>
                <button type="button" onClick={() => { setConfirm(false); }}>{t("common.cancel")}</button>
                <button type="button" className="lib-remove" disabled={working}
                  onClick={() => { void resolve(true); }}>{t("common.confirm")}</button>
              </>
            ) : (
              <>
                <button type="button" className="lib-remove" disabled={working}
                  onClick={() => { setConfirm(true); }}>{t("library.discard")}</button>
                {item.state !== "isolated" && (
                  <div className="lib-row">
                    <button type="button" disabled={working}
                      onClick={() => { void resolve(false); }}>{t("library.export")}</button>
                    <button type="button" disabled={working} className="lib-primary"
                      onClick={() => { setReview(true); }}>{t("library.import")}</button>
                  </div>
                )}
              </>
            )}
          </div>}
        </>
      )}
    </article>
  );
}
