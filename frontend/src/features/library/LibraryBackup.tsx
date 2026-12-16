/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { createBackup, type Backup } from "../../api/revisions";
import { useTranslation } from "../../i18n";
import { useReadingError } from "./useReadingError";

export interface BackupState {
  readonly working: boolean;
  readonly result?: Backup;
  readonly error?: string;
}

export function LibraryBackup({ libraryId, state, changed, confirm, setConfirm }: {
  readonly libraryId: string;
  readonly state: BackupState;
  readonly changed: (state: BackupState) => void;
  readonly confirm: boolean;
  readonly setConfirm: (value: boolean) => void;
}): React.JSX.Element {
  const { t } = useTranslation();
  const report = useReadingError();
  const { working, result, error } = state;

  async function save(): Promise<void> {
    if (working) return;
    setConfirm(false);
    changed({ working: true });
    try {
      changed({ working: false, result: await createBackup(libraryId) });
    } catch (error_: unknown) {
      changed({ working: false, error: report(error_) });
    }
  }

  return (
    <section className="lib-stack lib-backup">
      {confirm || working ? <>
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
