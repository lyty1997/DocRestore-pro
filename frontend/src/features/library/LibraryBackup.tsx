/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useState } from "react";

import { reason } from "../../api/library";
import { createBackup, type Backup } from "../../api/revisions";
import { useTranslation } from "../../i18n";

export function LibraryBackup({ libraryId }: {
  readonly libraryId: string;
}): React.JSX.Element {
  const { t } = useTranslation();
  const [working, setWorking] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const [result, setResult] = useState<Backup>();
  const [error, setError] = useState<string>();

  async function save(): Promise<void> {
    if (working) return;
    setWorking(true);
    setError(undefined);
    setResult(undefined);
    try {
      setResult(await createBackup(libraryId));
    } catch (error_: unknown) {
      setError(reason(error_));
    } finally {
      setWorking(false);
      setConfirm(false);
    }
  }

  return (
    <section className="lib-stack lib-backup">
      {confirm ? <>
        <p className="lib-note">{t("library.backupScope")}</p>
        <div className="lib-row">
          <button type="button" disabled={working}
            onClick={() => { setConfirm(false); }}>{t("common.cancel")}</button>
          <button type="button" disabled={working}
            onClick={() => { void save(); }}>{t(working ? "library.backingUp" : "library.confirmBackup")}</button>
        </div>
      </> : <button type="button" onClick={() => { setConfirm(true); }}>{t("library.backup")}</button>}
      {error && <p role="alert">{t("library.error", { reason: error })}</p>}
      {result && <div role="status" className="lib-note">
        <p>{t("library.backupDone", result)}</p>
        <code>backups/{result.backup_id}/</code>
        <p>{t("library.protectBackup")}</p>
      </div>}
    </section>
  );
}
