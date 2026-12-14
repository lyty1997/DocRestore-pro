/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useState } from "react";

import { newKey, reason } from "../../api/library";
import {
  deleteSource, pendingRemovals, reindex, retryRemoval,
  type Removal, type SourceDetails, type Target,
} from "../../api/revisions";
import { useTranslation } from "../../i18n";

interface Props {
  readonly changed: (result: Removal) => void;
}

export function PendingRemovals({ libraryId, changed }: Props & {
  readonly libraryId: string;
}): React.JSX.Element {
  const { t } = useTranslation();
  const [items, setItems] = useState<Removal[]>([]);
  const [error, setError] = useState<string>();
  const [working, setWorking] = useState(false);
  useEffect(() => {
    let closed = false;
    void pendingRemovals(libraryId).then((result) => {
      if (!closed) setItems(result);
    }).catch((error_: unknown) => {
      if (!closed) setError(reason(error_));
    });
    return () => { closed = true; };
  }, [libraryId]);

  async function retry(item: Removal): Promise<void> {
    if (working) return;
    setWorking(true);
    try {
      changed(await retryRemoval(item.operation_id));
    } catch (error_: unknown) {
      setError(reason(error_));
    } finally {
      setWorking(false);
    }
  }
  return <>
    {error && <p role="alert">{t("library.error", { reason: error })}</p>}
    {items.map((item) => (
      <div className="lib-row lib-warning" key={item.operation_id}>
        <div>
          <strong>{t("library.removing")}</strong>
          <p>{t("library.waitCleanup", { id: item.operation_id, n: item.pending_objects })} · {item.reason}</p>
        </div>
        <button type="button" disabled={working} onClick={() => { void retry(item); }}>
          {t("library.retryCleanup")}
        </button>
      </div>
    ))}
  </>;
}

export function SourceActions({ info, changed }: Props & {
  readonly info: SourceDetails;
}): React.JSX.Element {
  const { t } = useTranslation();
  const [key] = useState(newKey);
  const [ask, setAsk] = useState(false);
  const [error, setError] = useState<string>();
  const [working, setWorking] = useState(false);
  const [registered, setRegistered] = useState(false);
  const failed = info.jobs.some((item) => item.kind === "fulltext" && item.state === "failed");

  async function apply(remove: boolean): Promise<void> {
    if (working) return;
    setWorking(true);
    setError(undefined);
    const target: Target = { source_id: info.source_id, revision_id: info.current_revision_id };
    try {
      if (remove) changed(await deleteSource(target, key));
      else {
        await reindex(target, key);
        setRegistered(true);
      }
    } catch (error_: unknown) {
      setError(reason(error_));
    } finally {
      setWorking(false);
    }
  }
  return (
    <section className="lib-stack lib-actions">
      {error && <p role="alert">{t("library.error", { reason: error })}</p>}
      {ask ? <>
        <div className="lib-warning">
          <strong>{t("library.removeAll", { name: info.name, n: info.revisions.length })}</strong>
          <p>{t("library.removeScope")}</p>
        </div>
        <div className="lib-row">
          <button type="button" disabled={working} onClick={() => { setAsk(false); }}>
            {t("common.cancel")}
          </button>
          <button type="button" className="lib-remove" disabled={working}
            onClick={() => { void apply(true); }}>{t("common.confirm")}</button>
        </div>
      </> : (
        <div className="lib-row">
          {registered && <span role="status">{t("library.registered")}</span>}
          {failed && !registered && <button type="button" disabled={working}
            onClick={() => { void apply(false); }}>{t("library.rebuild")}</button>}
          <button type="button" className="lib-remove" disabled={working}
            onClick={() => { setAsk(true); }}>{t("library.removeSource")}</button>
        </div>
      )}
    </section>
  );
}
