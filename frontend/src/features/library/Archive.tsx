/*
 * SPDX-FileCopyrightText: 2026 lyty1997
 * SPDX-License-Identifier: Apache-2.0
 */

import { useEffect, useState } from "react";

import { canKeepPage } from "../../api/library";
import {
  downloadMaterial, readPage, sourceInfo, type ReadingPage, type Removal, type SourceDetails, type Target,
} from "../../api/revisions";
import { useTranslation } from "../../i18n";
import { issues } from "./issues";
import { LibraryBackup, type BackupState } from "./LibraryBackup";
import { PendingRemovals, SourceActions } from "./SourceActions";
import { useEntries } from "./useEntries";
import { useReadingError } from "./useReadingError";

export type ArchiveSelection = Target | "first" | "list";

interface BrowseProps {
  readonly libraryId: string;
  readonly target: ArchiveSelection;
  readonly removing: readonly string[];
  readonly navigate: (next: Target) => void;
  readonly changed: (result: Removal) => void;
}

interface Props extends BrowseProps {
  readonly version: number;
  readonly backup: BackupState;
  readonly updateBackup: (state: BackupState) => void;
  readonly remove: (target: Target) => void;
  readonly onAction: () => void;
}

type Actions = (info: SourceDetails) => React.ReactNode;

function Locations({ block }: {
  readonly block: ReadingPage["blocks"][number];
}): React.JSX.Element {
  const { t } = useTranslation();
  const { first_line: start, last_line: end } = block.span;
  const cells = new Map(block.table?.cells.map((cell) => [cell.number, cell]));
  return (
    <details>
      <summary>
        {start === end ? t("library.line", { n: start }) : t("library.positions", { start, end })}
        {" · "}{t("library.anchors")} {block.anchors.length}
      </summary>
      <p>{t("library.blockBytes", { id: block.block_id })}</p>
      {block.anchors.map((a) => {
        const cell = a.detail.number === undefined ? undefined : cells.get(a.detail.number);
        const label = [
          t("library.anchor." + a.kind), a.detail.page, a.detail.name, a.detail.bbox?.join(", "),
          cell && t("library.cellLocation", { row: cell.row, column: cell.column, n: cell.number }),
          cell && cell.headers.length > 0 && t("library.cellHeaders", { ids: cell.headers.join(", ") }),
          cell && cell.row_keys.length > 0 && t("library.rowKeys", { ids: cell.row_keys.join(", ") }),
        ].filter(Boolean).join(" · ");
        return <p key={a.anchor_id}>{label} · [{a.span.start}, {a.span.end})</p>;
      })}
    </details>
  );
}

function UnitReading({ page, unit }: {
  readonly page: ReadingPage;
  readonly unit: ReadingPage["units"][number];
}): React.JSX.Element {
  const { t } = useTranslation();
  const report = useReadingError();
  const [error, setError] = useState<string>();
  const blocks = page.blocks.filter((b) => b.unit_id === unit.unit_id);
  return (
    <section className="lib-stack lib-list">
      <div className="lib-row">
        <strong>{unit.name}</strong>
        <small>{t("library." + (unit.evidence.precision ?? "text"))}</small>
      </div>
      <div className="lib-blocks">
        {blocks.map((block) => (
          <section className="lib-block" key={block.block_id} id={"block-" + block.block_id}>
            <pre>{block.text}</pre>
            {block.reason && <p className="lib-warning">{t("library." + block.reason)}</p>}
            <Locations block={block} />
          </section>
        ))}
      </div>
      {unit.assets.map((asset) => (
        <div className="lib-row lib-asset" key={asset.ref.id}>
          <span>{t("library." + asset.ref.role)} · {asset.name}</span>
          <small>{asset.ref.size.toLocaleString()} B</small>
          <button type="button" onClick={() => {
            setError(undefined);
            void downloadMaterial(page, asset).catch((error_: unknown) => { setError(report(error_)); });
          }}>{t("library.download")}</button>
        </div>
      ))}
      {error && <p role="alert">{t("library.error", { reason: error })}</p>}
    </section>
  );
}

function Revision({ target, navigate, actions }: {
  readonly target: Target;
  readonly actions: Actions;
  readonly navigate: Props["navigate"];
}): React.JSX.Element {
  const { t, language } = useTranslation();
  const report = useReadingError();
  const [info, setInfo] = useState<SourceDetails>();
  const [reading, setReading] = useState<ReadingPage>();
  const [error, setError] = useState<string>();
  const [working, setWorking] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const source = target.source_id;
  const revision = target.revision_id;
  useEffect(() => {
    let closed = false;
    // 两个请求都可能先得知停读，另一个请求先断网也不能吞掉拒读结果。
    function failed(error_: unknown): undefined {
      if (!closed) setError(report(error_));
    }
    void Promise.all([
      sourceInfo(source).catch(failed),
      readPage({ source_id: source, revision_id: revision }).catch(failed),
    ]).then(([details, page]) => {
      if (closed || !details || !page) return;
      if (page.current !== (details.current_revision_id === revision)) {
        setError("REVISION_CHANGED");
        return;
      }
      setInfo(details);
      setReading(page);
    });
    return () => { closed = true; };
  }, [source, revision, attempt, report]);
  async function more(): Promise<void> {
    if (!reading?.next_cursor || working) return;
    setWorking(true);
    setError(undefined);
    try {
      const page = await readPage(target, reading.next_cursor);
      if (page.current !== reading.current) {
        setReading(undefined);
        setError("REVISION_CHANGED");
        return;
      }
      const seen = new Set(reading.units.map((unit) => unit.unit_id));
      setReading({
        ...page, blocks: [...reading.blocks, ...page.blocks],
        units: [...reading.units, ...page.units.filter((unit) => !seen.has(unit.unit_id))],
      });
    } catch (error_: unknown) {
      if (!canKeepPage(error_)) setReading(undefined);
      setError(report(error_));
    } finally {
      setWorking(false);
    }
  }
  if (error && !reading) return <div className="lib-stack">
    <p role="alert">{t("library.error", { reason: error })}</p>
    <button type="button" onClick={() => {
      setError(undefined);
      setInfo(undefined);
      setAttempt((last) => last + 1);
    }}>{t("common.retry")}</button>
  </div>;
  if (!info || !reading) return <p role="status">{t("common.loading")}</p>;
  const notes = issues({ units: reading.units, quality: reading.metadata.quality }, t);
  const { decision } = reading.metadata;
  return (
    <article className="lib-card lib-detail lib-stack lib-revision">
      <header>
        <small>{reading.metadata.format.toUpperCase()} · {t(reading.current ?
          "library.current" : "library.historical")}</small>
        <h2>{reading.metadata.name}</h2>
        <div className="lib-meta">
          <span>{t(decision.policy.local_only ? "library.localOnly" : "library.local")}</span>
          <span>{t("library." + decision.check)}</span>
          {decision.private_task && <span>{t("library.privateTask")}</span>}
          {reading.current && info.jobs.map((job) => (
            <span key={job.kind}>{t("library." + job.kind)} · {t("library.job." + job.state)}</span>
          ))}
        </div>
        {reading.current && info.jobs.length > 0 && <p className="lib-note">{t("library.jobsNotice")}</p>}
      </header>
      <label>
        {t("library.revision")}
        <select value={revision} onChange={(event) => {
          navigate({ source_id: source, revision_id: event.target.value });
        }}>
          {info.revisions.map((row) => (
            <option key={row.revision_id} value={row.revision_id}>
              {t(row.revision_id === info.current_revision_id ? "library.current" : "library.historical")}
              {" · "}{new Date(row.created_at).toLocaleString(language)} · {row.revision_id}
            </option>
          ))}
        </select>
      </label>
      {notes.length > 0 && <details open className="lib-warning">
        <summary>{t("library.warnings")} · {notes.length}</summary>
        <ul>{notes.map((note) => <li key={note}>{note}</li>)}</ul>
      </details>}
      {reading.units.map((unit) => <UnitReading key={unit.unit_id} unit={unit} page={reading} />)}
      {error && <p role="alert">{t("library.error", { reason: error })}</p>}
      {reading.next_cursor && <button type="button" disabled={working}
        onClick={() => { void more(); }}>{t("library.more")}</button>}
      {reading.current && actions(info)}
    </article>
  );
}

function Catalogue({ libraryId, target, navigate, changed, actions, removing, backup }: BrowseProps & {
  readonly actions: Actions;
  readonly backup: React.ReactNode;
}): React.JSX.Element {
  const { t, language } = useTranslation();
  const { page, error, loading, more, retry } = useEntries(libraryId);
  const rows = page?.items.filter((row) => !removing.includes(row.source_id));
  const first = rows?.[0];
  const active = target === "first"
    ? first && { source_id: first.source_id, revision_id: first.current_revision_id }
    : (target === "list" ? undefined : target);
  return (
    <>
    <PendingRemovals libraryId={libraryId} changed={changed} />
    <div className="lib-columns lib-archive">
      <div className="lib-stack lib-list">
        {error && <p role="alert">{t("library.error", { reason: error })}</p>}
        {error && !page && <button type="button" onClick={retry}>{t("common.retry")}</button>}
        {loading && <p role="status">{t("common.loading")}</p>}
        {rows?.length === 0 && <p className="lib-note">{t("library.empty")}</p>}
        {page && rows?.map((row) => (
          <button type="button" key={row.source_id} className="lib-item"
            aria-pressed={active?.source_id === row.source_id}
            onClick={() => { navigate({ source_id: row.source_id, revision_id: row.current_revision_id }); }}>
            <span>{row.name}</span>
            <small>{new Date(row.created_at).toLocaleString(language)} · {row.current_revision_id.slice(0, 10)}</small>
            <small>{row.collections.length === 0 ? t("library.unfiled") :
              page.collections.filter((c) => row.collections.includes(c.id)).map((c) => c.name).join(" · ")}</small>
          </button>
        ))}
        {page?.next_cursor && <button type="button" disabled={loading} onClick={more}>{t("library.more")}</button>}
        {page && backup}
      </div>
      {page && active && !removing.includes(active.source_id) &&
        <Revision key={active.revision_id} target={active} navigate={navigate} actions={actions} />}
      {target === "list" && rows && rows.length > 0 && <p className="lib-note">{t("library.noSelection")}</p>}
    </div>
    </>
  );
}

/** 清理使两种游标失效。只保留当前面板里尚未确认的选择，清单和正文重新读取。 */
export function Archive({ version, backup, updateBackup, remove, onAction, ...view }: Props): React.JSX.Element {
  const [deleting, setDeleting] = useState<Target>();
  const [confirm, setConfirm] = useState(false);
  function select(target: Target): void {
    setDeleting(undefined);
    view.navigate(target);
  }
  function actions(info: SourceDetails): React.ReactNode {
    const ask = deleting?.source_id === info.source_id && deleting.revision_id === info.current_revision_id;
    return <SourceActions info={info} remove={remove} ask={ask} setAsk={(open) => {
      onAction();
      setDeleting(open ? { source_id: info.source_id, revision_id: info.current_revision_id } : undefined);
    }} />;
  }
  // 确认期间首项可能被挤到下一页。关闭提示后恢复原有选择方式。
  const target = view.target === "first" && deleting ? deleting : view.target;
  return <Catalogue key={version} {...view} target={target} navigate={select} actions={actions}
    backup={<LibraryBackup libraryId={view.libraryId} state={backup} changed={updateBackup}
      confirm={confirm} setConfirm={(open) => { onAction(); setConfirm(open); }} />} />;
}
