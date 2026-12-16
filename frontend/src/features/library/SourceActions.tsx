/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useState } from "react";

import { newKey } from "../../api/library";
import {
  pendingRemovals, reindex, retryRemoval,
  type Removal, type SourceDetails, type Target,
} from "../../api/revisions";
import { useTranslation } from "../../i18n";
import { useReadingError } from "./useReadingError";

interface Props {
  readonly changed: (result: Removal) => void;
}

export function PendingRemovals({ libraryId, changed }: Props & {
  readonly libraryId: string;
}): React.JSX.Element {
  const { t } = useTranslation();
  const report = useReadingError();
  const [items, setItems] = useState<Removal[]>([]);
  const [error, setError] = useState<string>();
  const [working, setWorking] = useState(false);
  useEffect(() => {
    let closed = false;
    void pendingRemovals(libraryId).then((result) => {
      if (!closed) setItems(result);
    }).catch((error_: unknown) => {
      if (!closed) setError(report(error_));
    });
    return () => { closed = true; };
  }, [libraryId, report]);

  async function retry(item: Removal): Promise<void> {
    if (working) return;
    setWorking(true);
    try {
      changed(await retryRemoval(item.operation_id));
    } catch (error_: unknown) {
      setError(report(error_, "operation"));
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

export function SourceActions({ info, remove, ask, setAsk }: {
  readonly info: SourceDetails;
  readonly remove: (target: Target) => void;
  readonly ask: boolean;
  readonly setAsk: (value: boolean) => void;
}): React.JSX.Element {
  const { t } = useTranslation();
  const report = useReadingError();
  const [key] = useState(newKey);
  const [error, setError] = useState<string>();
  const [working, setWorking] = useState(false);
  const [registered, setRegistered] = useState(false);
  const failed = info.jobs.some((item) => item.kind === "fulltext" && item.state === "failed");

  const target: Target = { source_id: info.source_id, revision_id: info.current_revision_id };
  async function rebuild(): Promise<void> {
    if (working) return;
    setWorking(true);
    setError(undefined);
    try {
      await reindex(target, key);
      setRegistered(true);
    } catch (error_: unknown) {
      setError(report(error_));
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
            onClick={() => { setAsk(false); remove(target); }}>{t("common.confirm")}</button>
        </div>
      </> : (
        <div className="lib-row">
          {registered && <span role="status">{t("library.registered")}</span>}
          {failed && !registered && <button type="button" disabled={working}
            onClick={() => { void rebuild(); }}>{t("library.rebuild")}</button>}
          <button type="button" className="lib-remove" disabled={working}
            onClick={() => { setAsk(true); }}>{t("library.removeSource")}</button>
        </div>
      )}
    </section>
  );
}
